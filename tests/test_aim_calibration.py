import math
import random

from joymoco import aim_calibration
from joymoco.diagnostics import DiagnosticsService
from joymoco.engine import MappingEngine
from joymoco.model import Hand, SensorSample, Vector3
from joymoco.output import NullVirtualGamepad

UP = [0.0, math.cos(.35), math.sin(.35)]   # gravity in the Joy-Con's frame while pointing (a 20° canted grip)
PITCH = [1.0, 0.0, 0.0]                    # its local pitch axis
RATE = 10.0                                # °/s during each 1.8 s sweep -> 18° per sweep


def synthetic_session(sweep_scale=1.0, seed=3):
    rng = random.Random(seed)
    g, a = ({"t_ms": [], "x": [], "y": [], "z": []} for _ in range(2))
    wins = aim_calibration.windows()
    t = 0.0
    while t < aim_calibration.TOTAL_S * 1000:
        n = next((n for n, (k, s, e) in enumerate(wins) if s <= t < e), len(wins) - 1)
        key, prev = wins[n][0], wins[n - 1][0] if n else ""
        rate = RATE * sweep_scale
        yaw = -rate if key == "right" else rate if key == "back" and prev == "right" else 0.0  # right = -world yaw
        pitch = rate if key == "up" else -rate if key == "back" and prev == "up" else 0.0
        w = [yaw * UP[c] + pitch * PITCH[c] + rng.gauss(0, .3) + (.7 if c == 0 else -.4) for c in range(3)]
        for stream, vec in ((g, w), (a, UP)):
            stream["t_ms"].append(t)
            for c, k in enumerate("xyz"): stream[k].append(vec[c])
        t += 5.0
    return {"imu": {"right": {"gyro_dps": g, "accel_g": a}}, "markers_ms": {"start": 0.0}}


def test_guided_session_learns_how_you_point():
    result = aim_calibration.analyze(synthetic_session())
    assert result["ok"], result["problems"]
    assert result["invert_yaw"] is True
    assert abs(result["pitch"][0] - 1.0) < .02
    assert abs(result["measured"]["right_edge_deg"] - 18.0) < 1.0 and abs(result["measured"]["top_edge_deg"] - 18.0) < 1.0
    assert 1.0 <= result["tighten_dps"] <= 4.0 and result["sensitivity"] > 1.0
    assert math.isclose(result["vertical_scale"], 0.56, abs_tol=0.03)  # 16:9 screen, equal 18° sweeps both ways


def test_barely_moving_is_rejected_with_a_reason():
    result = aim_calibration.analyze(synthetic_session(sweep_scale=0.1))
    assert not result["ok"] and any("barely" in p for p in result["problems"])


def test_calibrated_aim_points_right_and_up_even_in_a_different_grip():
    source = {"type": "gyro_aim", "controller": "right", "gate": {"controller": "left", "button": "zl"},
              "full_stick_dps": 100.0, "anti_deadzone": 0.0, "tighten_dps": 0.0, "smooth_below_dps": 0.0, "auto_bias": False}
    result = aim_calibration.analyze(synthetic_session())
    aim_calibration.apply(source, result, "synthetic.json")
    source["sensitivity"] = source["vertical_scale"] = 1.0  # this test is about direction, not size
    engine = MappingEngine({"filtering": {"alpha": 1}, "gestures": [], "macros": [], "mappings": [
        {"id": "aim", "source": source, "output": {"control": "right_stick"}}]}, NullVirtualGamepad(), DiagnosticsService())
    clock = [0]
    def feed(up, yaw=0.0, pitch_axis=PITCH, pitch=0.0):
        clock[0] += 5_000_000
        engine.process(SensorSample(hand=Hand.LEFT, timestamp_ns=clock[0], buttons=frozenset({"zl"})))
        clock[0] += 5_000_000
        w = Vector3(*[yaw * up[c] + pitch * pitch_axis[c] for c in range(3)])
        engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=clock[0], gyro_dps=w, acceleration_g=Vector3(*up)))
        return engine.aim_states["aim"].last_output
    # Same grip as calibrated, then the wrist canted 25° the other way: still right = right, up = up.
    other_up = [0.0, math.cos(-.44), math.sin(-.44)]
    for up in (UP, other_up):
        for _ in range(80): feed(up)
        x, y = feed(up, yaw=-20.0)
        assert x > 0.15 and abs(y) < 0.02
        x, y = feed(up, pitch=20.0)
        assert y > 0.15 and abs(x) < 0.02
    assert source["aim_calibration"]["take"] == "synthetic.json" and source["pitch"] == result["pitch"]
