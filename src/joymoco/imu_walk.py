"""Walk mode (imu_walk mapping): Joy-Cons in your pockets drive Xbox left stick while you hold the walk button.

Hold the gate (e.g. a right-Joy-Con rail reporting as zl): the way your body faces at that moment is "forward".
From then on:

- **direction** = how far your body has turned since the press (both thighs' rotation about gravity, averaged):
  turn a quarter right and the stick points right; let go at a wall, face the open space, hold again;
- **how far the stick is pushed** = your walking pace: the thighs' swing (rotation *not* about gravity, so turning
  on the spot isn't walking), as an envelope that rises fast and falls a little slower, scaled between your
  calibrated standing-still level (`floor_dps` = 0) and your fast walk × `pace` (= full stick).

Gravity per leg is tracked by rotating the previous estimate with the gyro and pulling it gently toward the
accelerometer, so the thigh's own forward/back swing doesn't leak into the turn reading. The plain stick still
works: walk is added to it.

Heading helpers (each optional, all off by default; the Walk straight test in Take Lab scores every one on the same
march so you can see which helps you):

- ``straight_deadband_deg``: within ±N° of the way you latched, the stick points dead ahead (outside it the angle is
  rescaled so a quarter turn still reads 90°); ``straight_pull_dps`` also eases small drift back to straight while
  you're inside the band.
- ``stride_heading``: while walking, the direction only updates once per full left+right stride, to the average over
  that stride, so the thighs' per-step wobble never reaches the stick.
- ``still_rezero_s``: when both pockets have been still this long (even with the button held), re-zero each leg's
  gyro bias from that rest (warm pockets make the bias creep).
- ``direction``: ``"legs"`` (default), ``"latched"`` (throttle mode: legs set only how far the stick goes, direction
  stays the way you latched; turn with the camera), or ``"hand"`` (direction = how far that hand's Joy-Con turned).

Pure Python.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from .model import SensorSample

DEFAULTS = {"pace": 1.0, "floor_dps": 15.0, "brisk_dps": 120.0, "response_curve": 1.0, "attack_s": 0.12,
            "release_s": 0.4, "heading_smooth_s": 0.2, "gravity_blend": 0.02, "auto_bias": True,
            "straight_deadband_deg": 0.0, "straight_pull_dps": 0.0, "stride_heading": False, "stride_timeout_s": 2.5,
            "still_rezero_s": 0.0, "direction": "legs", "heading_hand": "right", "hand_sign": -1.0}
DIRECTIONS = ("legs", "latched", "hand")
STILL_DPS = 3.0
LEGS = ("left_leg", "right_leg")


def setting(source: dict, key: str):
    return source.get(key, DEFAULTS[key])


def _unit(v):
    n = math.sqrt(sum(c * c for c in v))
    return [c / n for c in v] if n > 0.1 else None  # bridges scale accel (~0.43 g): only the direction matters


def _dot(a, b): return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a, b): return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def thigh_up(track, w: list, accel: list, config: dict, source: dict, dt: float) -> list:
    """Thigh model (a leg calibrated by the march & turn setup): "up" may only tilt about the hip's swing axis.

    `up` = gravity in the Joy-Con's frame standing still, `lateral` = the axis the thigh swings about (horizontal,
    across the hips). The thigh's lift angle theta is integrated from the gyro about `lateral` and eased toward the
    accelerometer's reading only when it reads about 1 g (footfall jolts are ignored). A swing can then never leak
    into the turn reading: it turns "up" about the very axis it rotates around.
    """
    U, L = config["up"], config["lateral"]
    F = _cross(L, U)
    track.theta += math.radians(_dot(w, L)) * dt
    norm = math.sqrt(_dot(accel, accel))
    rest = float(config.get("g_norm") or 0.0)
    if norm > 0.1 and (not rest or abs(norm / rest - 1.0) < 0.15):
        measured = math.atan2(-_dot(accel, F) / norm, _dot(accel, U) / norm)
        diff = (measured - track.theta + math.pi) % (2 * math.pi) - math.pi
        track.theta += max(0.0, min(1.0, float(setting(source, "gravity_blend")))) * diff
    c, s_ = math.cos(track.theta), math.sin(track.theta)
    return [U[i] * c - F[i] * s_ for i in range(3)]


@dataclass
class LegTrack:
    gravity: list | None = None   # unit "up" (accelerometer direction) in the Joy-Con's frame
    bias: list | None = None      # gyro bias, °/s (starts from calibration, keeps learning while you stand)
    last_ts: int | None = None
    heading: float = 0.0          # ° turned since the gate was pressed, + = right
    envelope: float = 0.0         # swing °/s envelope
    still_for: float = 0.0        # s the leg has been at rest (bias learning waits for a settled rest)
    still_sum: list | None = None  # raw gyro summed over the current rest (for still_rezero_s)
    still_n: int = 0
    swing_axis: list | None = None  # the thigh's main swing axis (sign-free), to count steps
    theta: float = 0.0            # thigh model: lift angle about the swing axis, radians
    yaw_rate: float = 0.0         # last turn rate °/s (+ = right), for the setup's analysis
    swing_side: int = 0           # which way the thigh last swung hard: +1 / -1
    steps: int = 0                # one per full thigh cycle


@dataclass
class WalkState:
    legs: dict[str, LegTrack] = field(default_factory=dict)
    active: bool = False
    heading: float = 0.0          # smoothed combined heading, ° (+ = right), for the stick and the GUI
    pace: float = 0.0             # 0..1 stick push from walking pace
    output: tuple[float, float] = (0.0, 0.0)
    last_ns: int | None = None    # newest leg reading combined, for the heading smoothing's time step
    raw_heading: float = 0.0      # legs' heading before the helpers (for the GUI and the straight test)
    offset: float = 0.0           # straight_pull's correction, added to the legs' heading
    target: float = 0.0           # what the smoothing eases toward (held between strides with stride_heading)
    stride_sum: float = 0.0
    stride_n: int = 0
    stride_t: float = 0.0
    stride_marks: dict = field(default_factory=dict)
    hand: LegTrack | None = None  # direction = "hand": that Joy-Con's turn, tracked like a leg


def update_leg(sample: SensorSample, config: dict, track: LegTrack, source: dict, engaged: bool) -> None:
    """Fold one reading into a leg's gravity, heading (while engaged), swing envelope and bias (once per reading)."""
    if sample.timestamp_ns == track.last_ts: return
    dt = 0.0 if track.last_ts is None else max(0.0, min(0.05, (sample.timestamp_ns - track.last_ts) / 1e9))
    track.last_ts = sample.timestamp_ns
    if track.bias is None: track.bias = list(config.get("bias", [0.0, 0.0, 0.0]))
    raw = [sample.gyro_dps.x, sample.gyro_dps.y, sample.gyro_dps.z]
    w = [raw[c] - track.bias[c] for c in range(3)]
    accel = [sample.acceleration_g.x, sample.acceleration_g.y, sample.acceleration_g.z]
    if "lateral" in config and "up" in config:
        g = track.gravity = thigh_up(track, w, accel, config, source, dt)
    else:
        up = _unit(accel)
        g = track.gravity
        if g is None:
            track.gravity = up; return
        # A world-fixed direction seen from the sensor turns the other way: dg/dt = -ω × g.
        r = [math.radians(c) * dt for c in w]
        g = _unit([g[0] - (r[1] * g[2] - r[2] * g[1]), g[1] - (r[2] * g[0] - r[0] * g[2]), g[2] - (r[0] * g[1] - r[1] * g[0])]) or g
        if up:
            k = max(0.0, min(1.0, float(setting(source, "gravity_blend"))))
            g = _unit([g[c] * (1 - k) + up[c] * k for c in range(3)]) or g
        track.gravity = g
    along = _dot(w, g)
    leak = config.get("leak")  # learned from your straight march: the part of the reading your stride fakes
    yaw = (along - (_dot(leak, w) if leak else 0.0)) * float(config.get("sign", 1.0)) * float(config.get("gain", 1.0))
    track.yaw_rate = yaw
    swing = math.sqrt(max(0.0, _dot(w, w) - along * along))
    if engaged: track.heading += yaw * dt
    if dt:
        tau = float(setting(source, "attack_s")) if swing > track.envelope else float(setting(source, "release_s"))
        track.envelope += (1.0 - math.exp(-dt / max(0.01, tau))) * (swing - track.envelope)
    # Standing still and not walking: let the bias creep toward the resting reading so drift can't build up.
    if math.sqrt(_dot(w, w)) < STILL_DPS:
        track.still_for += dt
        if track.still_for > 0.2:  # skip the settle right after moving
            track.still_sum = [a + b for a, b in zip(track.still_sum or [0.0] * 3, raw)]; track.still_n += 1
    else:
        track.still_for, track.still_sum, track.still_n = 0.0, None, 0
    if not engaged and setting(source, "auto_bias") and track.still_for > 0.5:
        track.bias = [track.bias[c] * .995 + raw[c] * .005 for c in range(3)]
    _count_steps(track, [w[c] - along * g[c] for c in range(3)], g, source)


def _count_steps(track: LegTrack, perp: list, g: list, source: dict) -> None:
    """A step = the thigh swinging hard one way after swinging hard the other (sign along its main swing axis)."""
    size = math.sqrt(_dot(perp, perp))
    if size < 20.0: return
    v = [c / size for c in perp]
    if track.swing_axis is None:
        track.swing_axis = v; return
    if _dot(v, track.swing_axis) < 0: v = [-c for c in v]
    a = [track.swing_axis[c] * 0.97 + v[c] * 0.03 for c in range(3)]
    a = [a[c] - _dot(a, g) * g[c] for c in range(3)]  # the swing axis is horizontal
    track.swing_axis = _unit(a) or track.swing_axis
    s = _dot(perp, track.swing_axis)
    hard = max(30.0, float(setting(source, "floor_dps")) * 1.5)
    if abs(s) < hard: return
    side = 1 if s > 0 else -1
    if side == 1 and track.swing_side == -1: track.steps += 1
    track.swing_side = side


def pace_value(envelope: float, source: dict) -> float:
    """Swing envelope °/s -> stick push 0..1: floor (standing) = 0, your fast walk × pace = full."""
    floor = max(0.0, float(setting(source, "floor_dps")))
    full = max(floor + 5.0, float(setting(source, "brisk_dps")) * max(0.1, float(setting(source, "pace"))))
    if envelope <= floor: return 0.0
    return min(1.0, (envelope - floor) / (full - floor)) ** max(0.1, float(setting(source, "response_curve")))


def engage(state: WalkState) -> None:
    """Gate pressed: the way you face right now is forward."""
    for track in state.legs.values(): track.heading = 0.0
    if state.hand: state.hand.heading = 0.0
    state.heading = state.raw_heading = state.offset = state.target = 0.0
    state.stride_sum, state.stride_n, state.stride_t, state.stride_marks = 0.0, 0, 0.0, {}


def rezero_if_still(state: WalkState, source: dict) -> bool:
    """still_rezero_s: both pockets resting that long -> each leg's bias = its resting average. True if it did."""
    need = float(setting(source, "still_rezero_s"))
    legs = list(state.legs.values())
    if need <= 0 or not legs or any(t.still_for < need + 0.2 or t.still_n < 10 for t in legs): return False
    for t in legs:
        t.bias = [c / t.still_n for c in t.still_sum]
        t.still_for, t.still_sum, t.still_n = 0.0, None, 0  # re-arm: the next full rest re-zeroes again
    return True


def shape_heading(heading: float, source: dict) -> float:
    """straight_deadband_deg: inside ±band = straight ahead; outside, rescaled so ±90° still reads ±90°."""
    band = max(0.0, min(45.0, float(setting(source, "straight_deadband_deg"))))
    if not band: return heading
    a = abs(heading)
    if a <= band: return 0.0
    out = (a - band) * 90.0 / (90.0 - band) if a < 90.0 else a
    return math.copysign(out, heading)


def combine(state: WalkState, source: dict, dt: float) -> tuple[float, float]:
    """Both legs -> (heading, pace) -> stick vector. Heading is lightly smoothed (thighs wobble every step)."""
    legs = state.legs
    if not legs: return 0.0, 0.0
    rezero_if_still(state, source)
    state.pace = pace_value(sum(t.envelope for t in legs.values()) / len(legs), source)
    weights = {name: max(0.0, float(source.get("legs", {}).get(name, {}).get("weight", 1.0))) for name in legs}
    total = sum(weights.values()) or 1.0
    state.raw_heading = (sum(t.heading * weights[n] for n, t in legs.items()) / total if sum(weights.values())
                         else sum(t.heading for t in legs.values()) / len(legs))
    direction = setting(source, "direction")
    if direction == "latched": heading = 0.0
    else: heading = (state.hand.heading if state.hand else 0.0) if direction == "hand" else state.raw_heading
    heading += state.offset
    # straight_pull: inside the straight band, ease the drift back to dead ahead.
    band, pull = float(setting(source, "straight_deadband_deg")), float(setting(source, "straight_pull_dps"))
    if direction != "latched" and band > 0 and pull > 0 and abs(heading) <= band:
        step = math.copysign(min(abs(heading), pull * dt), heading)
        heading -= step; state.offset -= step
    # stride_heading: while walking, move the target once per full left+right stride (to that stride's average).
    if setting(source, "stride_heading") and state.pace > 0:
        state.stride_sum += heading * dt; state.stride_t += dt  # time-weighted: the engine also ticks with dt = 0
        done = all(t.steps > state.stride_marks.get(name, t.steps) for name, t in legs.items())
        if not state.stride_marks or done or state.stride_t >= float(setting(source, "stride_timeout_s")):
            if state.stride_marks and state.stride_t > 0: state.target = state.stride_sum / state.stride_t
            state.stride_marks = {name: t.steps for name, t in legs.items()}
            state.stride_sum, state.stride_n, state.stride_t = 0.0, 0, 0.0
    else:
        state.target = heading
        state.stride_sum, state.stride_n, state.stride_t, state.stride_marks = 0.0, 0, 0.0, {}
    tau = max(0.0, float(setting(source, "heading_smooth_s")))
    k = 1.0 if not tau else 1.0 - math.exp(-dt / tau)
    state.heading += k * (state.target - state.heading)
    h = math.radians(shape_heading(state.heading, source))
    state.output = (state.pace * math.sin(h), state.pace * math.cos(h))
    return state.output


def walk_readings(readings: dict, configs: dict, source: dict, engaged_from_ms: float, until_ms: float,
                  hand_readings=None, hand_config=None):
    """Offline replay of the engine's walk loop: readings {leg: [(t_ms, gyro, accel)]} -> per-tick rows.

    Each row: (t_ms, output heading ° (after the helpers), raw legs heading °, pace, {leg: heading °}, {leg: steps}).
    """
    from .model import Hand, SensorSample, Vector3
    events = sorted([(t, leg, g, a) for leg, rows in readings.items() for t, g, a in rows]
                    + [(t, "_hand", g, a) for t, g, a in (hand_readings or [])], key=lambda e: e[0])
    state, rows, last, engaged = WalkState(), [], None, False
    for t, leg, gyro, accel in events:
        if t > until_ms: break
        if not engaged and t >= engaged_from_ms:
            engaged = True; engage(state)
        sample = SensorSample(hand=Hand.LEFT_LEG, timestamp_ns=int(t * 1e6) + 1, gyro_dps=Vector3(*gyro),
                              acceleration_g=Vector3(*accel))
        if leg == "_hand":
            state.hand = state.hand or LegTrack()
            update_leg(sample, hand_config or {"sign": float(setting(source, "hand_sign"))}, state.hand, source, engaged)
            continue
        update_leg(sample, configs[leg], state.legs.setdefault(leg, LegTrack()), source, engaged)
        if not engaged: continue
        dt = 0.0 if last is None else max(0.0, min(0.05, (t - last) / 1000))
        last = t
        combine(state, source, dt)
        rows.append((t, shape_heading(state.heading, source), state.raw_heading, state.pace,
                     {n: tr.heading for n, tr in state.legs.items()}, {n: tr.steps for n, tr in state.legs.items()}))
    return rows
