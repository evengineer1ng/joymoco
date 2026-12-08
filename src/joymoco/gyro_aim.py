"""Gyro + thumbstick aiming through a game's right stick (BotW-bow style).

Why this exists: a game only reads a stick as a camera *rate* and runs it through its own inner dead zone and
response curve. Feeding raw gyro °/s into the stick (``gyro_analog``) therefore loses every slow, fine
correction inside that dead zone and jumps once past it. This works the other way round:

1. Both inputs are expressed as a "camera rate fraction" r in [0, 1], where 1 = the game's full-stick turn rate.
   - Physical stick: radial dead zone for Joy-Con drift, optional curve, then linear -> r.
   - Gyro: °/s -> small-motion tightening (kills hand tremor/bias) -> soft smoothing of *only* small motions
     -> × sensitivity (in-game degrees per real degree) / full_stick_dps -> r.
2. The two are **added** (stick for big turns, gyro for fine aim, either or both at once).
3. Anti-deadzone: the game is handed ``anti_deadzone + (1 - anti_deadzone) * |r|`` so that, with the in-game
   response curve set to Linear, the camera turns at exactly r × full speed. The smallest gyro motion moves the
   camera; nothing is lost inside the game's dead zone.

Gyro is only added while ``gate`` holds (e.g. ZL = aim), and only when ``gyro_enabled`` (the JoyMoCo toggle).
The stick always works. Releasing the gate drops gyro instantly, nothing latches.

Yaw can be ``"world"``: rotation about the gravity direction (from the accelerometer), so turning your hand left
or right turns the camera regardless of how the Joy-Con is tilted in your grip. Pitch is a local gyro axis.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from .model import SensorSample, Vector3

DEFAULTS = {
    "gyro_enabled": True, "yaw": "world", "pitch": "x", "invert_yaw": False, "invert_pitch": False,
    "sensitivity": 1.0, "vertical_scale": 1.0, "full_stick_dps": 180.0, "anti_deadzone": 0.2,
    "tighten_dps": 2.5, "smooth_below_dps": 8.0, "auto_bias": True,
    "stick_deadzone": 0.12, "stick_curve": 1.0, "two_hand": True, "two_hand_tolerance": 0.5,
    # Up/down through the game's stick: many games pitch slower than they yaw and some have a bigger vertical dead
    # zone. None = same as the left/right value.
    "full_stick_dps_pitch": None, "anti_deadzone_pitch": None,
    "output": "stick",  # "stick" (game) | "mouse_desktop" (exact cursor, a proving ground) | "mouse_game" (relative)
}
OUTPUTS = ("stick", "mouse_desktop", "mouse_game")
ASSUMED_HALF_FOV_DEG = 25.0  # same assumption the guided calibration seeds sensitivity with


def setting(source: dict, key: str):
    return source.get(key, DEFAULTS[key])


def pitch_value(source: dict, key: str) -> float:
    """The up/down variant of `full_stick_dps` / `anti_deadzone`: its own `<key>_pitch` when set, else the shared one."""
    own = source.get(f"{key}_pitch")
    return float(setting(source, key) if own is None else own)


@dataclass
class HandTrack:
    """Per-Joy-Con runtime: gravity estimate, learned drift bias, and its latest yaw/pitch rates."""
    gravity: Vector3 | None = None
    bias: Vector3 = field(default_factory=Vector3)
    last_ts: int | None = None  # timestamp of the reading already integrated
    rates: tuple[float, float] = (0.0, 0.0)
    gyro: Vector3 = field(default_factory=Vector3)  # latest reading with bias removed


@dataclass
class GyroAimState:
    hands: dict[str, HandTrack] = field(default_factory=dict)
    ema: tuple[float, float] = (0.0, 0.0)
    gyro_active: bool = False
    two_handed: bool = False  # the last combined rate averaged both hands (rifle grip)
    last_rates: tuple[float, float] = (0.0, 0.0)  # combined yaw/pitch °/s, for the GUI readout
    last_output: tuple[float, float] = (0.0, 0.0)
    fraction: tuple[float, float] = (0.0, 0.0)  # current gyro rate fraction (0 while the gate is closed)
    mouse_ns: int | None = None  # time of the last mouse step
    mouse_pos: tuple[float, float] | None = None  # desktop mode: sub-pixel cursor position we placed
    mouse_set: tuple[int, int] | None = None  # desktop mode: the integer position last sent
    mouse_rem: tuple[float, float] = (0.0, 0.0)  # game mode: sub-pixel remainder
    clicks: dict = field(default_factory=dict)


def hand_settings(source: dict, hand: str) -> dict:
    """A hand's settings: the mapping's, overridden by its `hands.<hand>` block (grip-specific axes/signs)."""
    return {**source, **source.get("hands", {}).get(hand, {})}


def gyro_hands(source: dict) -> list[str]:
    """Every hand that can aim (the `hands` block, if any), primary (`controller`) first."""
    primary = str(source.get("controller", "right"))
    return [primary] + [h for h in source.get("hands", {}) if h != primary]


def _unit(v: Vector3) -> Vector3 | None:
    n = math.sqrt(v.x * v.x + v.y * v.y + v.z * v.z)
    # Only the direction matters; bridges scale accel (Switch2Connect reads ~0.43 g at rest), so the cutoff is low.
    return Vector3(v.x / n, v.y / n, v.z / n) if n > 0.1 else None


def _dot(a: Vector3, b: Vector3) -> float:
    return a.x * b.x + a.y * b.y + a.z * b.z


def stick_rate(x: float, y: float, source: dict) -> tuple[float, float]:
    """Physical stick -> rate fraction: radial dead zone rescale, then optional curve on the magnitude."""
    deadzone = max(0.0, min(0.95, float(setting(source, "stick_deadzone"))))
    magnitude = min(1.0, math.hypot(x, y))
    if magnitude <= deadzone: return 0.0, 0.0
    scaled = (magnitude - deadzone) / (1.0 - deadzone)
    scaled **= max(0.1, float(setting(source, "stick_curve")))
    return x / magnitude * scaled, y / magnitude * scaled


def update_track(sample: SensorSample, source: dict, track: HandTrack, learn_bias: bool) -> None:
    """Fold one reading into a hand's gravity estimate and (when allowed) its drift bias; keep its debiased gyro."""
    measured = _unit(sample.acceleration_g)
    if measured:
        g = track.gravity
        track.gravity = measured if g is None else (_unit(Vector3(g.x * .95 + measured.x * .05,
            g.y * .95 + measured.y * .05, g.z * .95 + measured.z * .05)) or g)
    raw = sample.gyro_dps
    if learn_bias and setting(source, "auto_bias"):
        # Not aiming and barely moving: let the bias estimate creep toward the resting reading, so a Joy-Con's
        # slow drift is gone by the time you aim. Never learns while aiming, so it can't eat real motion.
        if math.sqrt(raw.x ** 2 + raw.y ** 2 + raw.z ** 2) < 4.0:
            b = track.bias
            track.bias = Vector3(b.x * .995 + raw.x * .005, b.y * .995 + raw.y * .005, b.z * .995 + raw.z * .005)
    track.gyro = raw.minus(track.bias)


def track_rates(track: HandTrack, source: dict) -> tuple[float, float]:
    """Yaw/pitch °/s of a hand's latest debiased reading under `source` (that hand's settings, see hand_settings).

    `yaw: "world"` = rotation about gravity. `pitch` is either a raw axis name or a measured local vector [x, y, z];
    a vector is projected onto the horizontal plane first, so pitch stays pitch with a canted wrist or while the
    weapon points up/down.
    """
    gyro, g = track.gyro, track.gravity
    yaw_axis = str(setting(source, "yaw"))
    yaw = _dot(gyro, g) if yaw_axis == "world" and g is not None else gyro.axis(yaw_axis if yaw_axis in {"x", "y", "z"} else "y")
    pitch_setting = setting(source, "pitch")
    if isinstance(pitch_setting, (list, tuple)) and len(pitch_setting) == 3:
        axis = Vector3(*map(float, pitch_setting))
        if g is not None:
            k = _dot(axis, g)
            axis = _unit(Vector3(axis.x - k * g.x, axis.y - k * g.y, axis.z - k * g.z)) or axis
        pitch = _dot(gyro, axis)
    else:
        pitch = gyro.axis(str(pitch_setting) if pitch_setting in {"x", "y", "z"} else "x")
    if setting(source, "invert_yaw"): yaw = -yaw
    if setting(source, "invert_pitch"): pitch = -pitch
    track.rates = (yaw, pitch)
    return yaw, pitch


def gyro_rates(sample: SensorSample, source: dict, track: HandTrack, learn_bias: bool) -> tuple[float, float]:
    update_track(sample, source, track, learn_bias)
    return track_rates(track, source)


def combine_hands(rates: list[tuple[float, float]], source: dict) -> tuple[tuple[float, float], bool]:
    """Primary hand's rates, or the average of all hands when they rotate together (a two-handed rifle grip).

    A rigid two-handed hold turns both Joy-Cons by the same angle, so each gyro reads the same rotation and the
    average is exact with less noise. A free off-hand (pistol: left hand just on ZL) disagrees, so it is ignored.
    """
    primary = rates[0]
    if len(rates) < 2 or not setting(source, "two_hand"): return primary, False
    tolerance = float(setting(source, "two_hand_tolerance"))
    for other in rates[1:]:
        gap = math.hypot(other[0] - primary[0], other[1] - primary[1])
        if gap > tolerance * max(math.hypot(*primary), math.hypot(*other)) + 3.0: return primary, False
    n = len(rates)
    return (sum(r[0] for r in rates) / n, sum(r[1] for r in rates) / n), True


def gyro_rate_fraction(yaw: float, pitch: float, source: dict, state: GyroAimState) -> tuple[float, float]:
    """°/s -> camera rate fraction, with tightening and soft (small-motion-only) smoothing."""
    magnitude = math.hypot(yaw, pitch)
    tighten = max(0.0, float(setting(source, "tighten_dps")))
    if tighten and magnitude < tighten:
        # Smooth (not hard-cut) suppression: tremor and leftover bias shrink quadratically, real slow aim survives.
        yaw, pitch = yaw * magnitude / tighten, pitch * magnitude / tighten
    smooth = max(0.0, float(setting(source, "smooth_below_dps")))
    ema = (state.ema[0] * .75 + yaw * .25, state.ema[1] * .75 + pitch * .25)
    state.ema = ema
    if smooth:
        # Large, deliberate motion passes through unsmoothed (no lag on flicks); small motion blends in the EMA.
        direct = max(0.0, min(1.0, (magnitude - smooth / 2) / (smooth / 2)))
        yaw = yaw * direct + ema[0] * (1 - direct)
        pitch = pitch * direct + ema[1] * (1 - direct)
    sensitivity = float(setting(source, "sensitivity"))
    return (yaw * sensitivity / max(1.0, float(setting(source, "full_stick_dps"))),
            pitch * sensitivity * float(setting(source, "vertical_scale")) / max(1.0, pitch_value(source, "full_stick_dps")))


def to_game_stick(rx: float, ry: float, source: dict) -> tuple[float, float]:
    """Rate fraction -> stick value the game should receive (anti-deadzone, radial, clamped)."""
    magnitude = math.hypot(rx, ry)
    if magnitude <= 1e-6: return 0.0, 0.0
    # Per-direction anti-deadzone: an ellipse between the left/right and the up/down value, so straight up/down gets
    # the vertical dead zone, straight sideways the horizontal one, and diagonals blend (direction is kept).
    ax = max(0.0, min(0.9, float(setting(source, "anti_deadzone"))))
    ay = max(0.0, min(0.9, pitch_value(source, "anti_deadzone")))
    adz = math.hypot(ax * rx / magnitude, ay * ry / magnitude)
    out = adz + (1.0 - adz) * min(1.0, magnitude)
    return max(-1.0, min(1.0, rx / magnitude * out)), max(-1.0, min(1.0, ry / magnitude * out))
