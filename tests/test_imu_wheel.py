import math
import random

from joymoco import wheel_calibration
from joymoco.diagnostics import DiagnosticsService
from joymoco.engine import MappingEngine
from joymoco.model import Hand, SensorSample, Vector3
from joymoco.output import NullVirtualGamepad

# How each Joy-Con sits in a wheel grip: its own wheel axis and the gravity direction when level (both local frame).
GRIP = {"right": ([0.0, 0.0, 1.0], [0.0, 0.43, 0.0]),       # bridges scale accel (~0.43 g), only direction matters
        "left": ([-1.0, 0.0, 0.0], [0.0, 0.0, -0.43])}
LOCK = 90.0


def rotate(v, k, deg):
    """Rodrigues: v rotated by deg about unit axis k."""
    p = math.radians(deg); c, s = math.cos(p), math.sin(p)
    kxv = [k[1] * v[2] - k[2] * v[1], k[2] * v[0] - k[0] * v[2], k[0] * v[1] - k[1] * v[0]]
    kv = sum(a * b for a, b in zip(k, v))
    return [v[i] * c + kxv[i] * s + k[i] * kv * (1 - c) for i in range(3)]


def wheel_angle_at(t_ms):
    """Scripted wheel angle (°) following the guided steps, with smooth ramps."""
    for key, start, end in wheel_calibration.windows():
        if start <= t_ms < end:
            f = (1 - math.cos(math.pi * (t_ms - start) / (end - start))) / 2
            if key == "back": return None  # the caller ramps from the last held lock back to level
            return {"right": LOCK * f, "hold_right": LOCK, "left": -LOCK * f, "hold_left": -LOCK}.get(key, 0.0)
    return 0.0


def synthetic_session(left_follows=True, gate=("right", "sr"), seed=5):
    rng = random.Random(seed)
    imu = {h: {"gyro_dps": {"t_ms": [], "x": [], "y": [], "z": []}, "accel_g": {"t_ms": [], "x": [], "y": [], "z": []}}
           for h in ("right", "left")}
    polled = {h: {"t_ms": [], "buttons": []} for h in ("right", "left")}
    angle, prev_angle, t = 0.0, 0.0, 0.0
    wins = wheel_calibration.windows()
    last_hold = 0.0
    while t < wheel_calibration.TOTAL_S * 1000:
        n = next((n for n, (k, s, e) in enumerate(wins) if s <= t < e), len(wins) - 1)
        key, start, end = wins[n]
        scripted = wheel_angle_at(t)
        if scripted is None:  # "back": ramp from the previous hold to level
            f = (1 - math.cos(math.pi * (t - start) / (end - start))) / 2
            scripted = last_hold * (1 - f)
        if key.startswith("hold"): last_hold = scripted
        angle = scripted
        rate = (angle - prev_angle) / 0.015 if t else 0.0
        for hand in ("right", "left"):
            axis, level = GRIP[hand]
            a, r = (angle, rate) if (hand == "right" or left_follows) else (rng.gauss(0, 10), rng.gauss(0, 40))
            g = [r * axis[c] + rng.gauss(0, .4) + (.6 if c == 1 else -.3) for c in range(3)]
            acc = rotate(level, axis, -a)
            for name, vec in (("gyro_dps", g), ("accel_g", acc)):
                s = imu[hand][name]; s["t_ms"].append(t)
                for c, k in enumerate("xyz"): s[k].append(vec[c] + rng.gauss(0, .004) if name == "accel_g" else vec[c])
            held = {gate[1]} if gate and hand == gate[0] and t > 2500 else set()
            if hand == "left" and rng.random() < .1: held.add("zl")  # stray presses must not be taken as the gate
            polled[hand]["t_ms"].append(t); polled[hand]["buttons"].append(sorted(held))
        prev_angle = angle
        t += 15.0  # ~65 readings/s, like Switch2Connect
    return {"imu": imu, "polled": polled, "markers_ms": {"start": 0.0}}


def test_guided_wheel_session_measures_axis_level_locks_and_gate():
    result = wheel_calibration.analyze(synthetic_session())
    assert result["ok"], result["problems"]
    right, left = result["hands"]["right"], result["hands"]["left"]
    assert right["axis"][2] > .99 and left["axis"][0] < -.99          # signed so turning right reads +
    assert abs(result["measured"]["right"]["right_lock_deg"] - LOCK) < 3
    assert abs(result["full_lock_deg"] - 0.9 * LOCK) < 3
    assert result["gate"] == {"controller": "right", "button": "sr"}


def test_a_left_hand_that_doesnt_turn_with_the_wheel_is_left_out():
    result = wheel_calibration.analyze(synthetic_session(left_follows=False))
    assert list(result["hands"]) == ["right"]


def test_no_held_button_is_reported():
    result = wheel_calibration.analyze(synthetic_session(gate=None))
    assert not result["ok"] and any("hold your wheel button" in p for p in result["problems"])


def wheel_engine():
    source = {"type": "imu_wheel"}
    wheel_calibration.apply(source, wheel_calibration.analyze(synthetic_session()), "synthetic.json")
    profile = {"filtering": {"alpha": 1}, "gestures": [], "macros": [], "mappings": [
        {"id": "move", "source": {"type": "stick", "controller": "left", "stick": "right", "deadzone": 0.1},
         "output": {"control": "left_stick"}},
        {"id": "wheel", "source": source, "output": {"control": "left_stick"}}]}
    return MappingEngine(profile, NullVirtualGamepad(), DiagnosticsService()), source


def drive(engine, clock, angle, held=True, rate=0.0, extra_bias=0.0, stick=(0.0, 0.0)):
    for hand in ("left", "right"):
        axis, level = GRIP[hand]
        clock[0] += 7_500_000
        gyro = Vector3(*[rate * axis[c] + (.6 if c == 1 else -.3) + extra_bias for c in range(3)])
        engine.process(SensorSample(hand=Hand(hand), timestamp_ns=clock[0], gyro_dps=gyro,
            acceleration_g=Vector3(*rotate(level, axis, -angle)), stick2_x=stick[0], stick2_y=stick[1],
            buttons=frozenset({"sr"}) if held and hand == "right" else frozenset()))
    return engine.state.left_stick


def test_holding_the_gate_steers_and_releasing_hands_back_the_stick():
    engine, source = wheel_engine()
    clock = [0]
    full = source["full_lock_deg"]
    x, _ = drive(engine, clock, full / 2)
    assert abs(x - (full / 2 - 1.5) / (full - 1.5)) < .02     # engages at the absolute gravity angle at once
    x, _ = drive(engine, clock, -full * 1.2)
    for _ in range(150): x, _ = drive(engine, clock, -full * 1.2)  # angle jumped with no gyro motion: gravity catches up
    assert x == -1.0
    x, y = drive(engine, clock, 30, held=False, stick=(0.0, 0.8))
    assert x == 0.0 and y > 0.7                                # released: the Joy-Con stick drives again
    assert engine.wheel_active is False


def test_wheel_angle_never_drifts_while_held_level():
    engine, _ = wheel_engine()
    clock = [0]
    for _ in range(600): x, _ = drive(engine, clock, 0.0, extra_bias=3.0)  # 9 s with an uncalibrated 3 °/s drift
    assert abs(x) < .02


def test_braking_with_zl_while_steering_does_not_swing_the_camera():
    engine, _ = wheel_engine()
    engine.profile["mappings"].append({"id": "aim", "source": {"type": "gyro_aim", "controller": "right", "yaw": "z",
        "pitch": "x", "gate": {"controller": "left", "button": "zl"}, "anti_deadzone": 0.0, "tighten_dps": 0.0,
        "smooth_below_dps": 0.0, "auto_bias": False}, "output": {"control": "right_stick"}})
    clock = [0]
    for _ in range(5): drive(engine, clock, 20.0)
    for hand, buttons in (("left", {"zl"}), ("right", {"sr"})):   # brake (ZL) while turning the wheel fast
        clock[0] += 7_500_000
        engine.process(SensorSample(hand=Hand(hand), timestamp_ns=clock[0], buttons=frozenset(buttons),
            gyro_dps=Vector3(0, 0, 120), acceleration_g=Vector3(*rotate(GRIP[hand][1], GRIP[hand][0], -20))))
    assert engine.wheel_active and engine.state.right_stick == (0.0, 0.0)
