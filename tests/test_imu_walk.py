import math
import random

from joymoco import walk_calibration, walk_straight_test
from joymoco.diagnostics import DiagnosticsService
from joymoco.engine import MappingEngine
from joymoco.model import Hand, SensorSample, Vector3
from joymoco.output import NullVirtualGamepad


def rot(axis, deg):
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    if axis == "x": return [[1, 0, 0], [0, c, -s], [0, s, c]]
    if axis == "y": return [[c, 0, s], [0, 1, 0], [-s, 0, c]]
    return [[c, -s, 0], [s, c, 0], [0, 0, 1]]


def mul(a, b): return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]
def apply(m, v): return [sum(m[i][k] * v[k] for k in range(3)) for i in range(3)]
def transpose(m): return [[m[j][i] for j in range(3)] for i in range(3)]


# How each Joy-Con sits in its pocket (sensor -> thigh frame: x across the hips, y forward, z up the thigh).
MOUNT = {"left_leg": mul(rot("z", 70), rot("y", 100)), "right_leg": mul(rot("x", -80), rot("z", -30))}
BIAS = {"left_leg": [0.8, -0.5, 0.3], "right_leg": [-0.4, 0.6, -0.7]}
GAIT = {"walk": (22.0, 0.9), "brisk": (32.0, 1.25)}  # thigh swing amplitude °, stride Hz


class Body:
    """Integrates a walker: heading (° turned right) and each thigh's swing; yields both legs' sensor readings."""
    def __init__(self, seed=3, bias_creep=None):
        self.rng, self.t, self.heading, self.phase = random.Random(seed), 0.0, 0.0, 0.0
        self.bias = {leg: list(v) for leg, v in BIAS.items()}
        self.bias_creep = bias_creep or {}  # °/s per s: a warming Joy-Con's bias walks away from its calibration

    def step(self, dt, gait=None, turn_rate=0.0):
        amp, hz = GAIT[gait] if gait else (0.0, 0.0)
        self.t += dt; self.phase += 2 * math.pi * hz * dt; self.heading += turn_rate * dt
        for leg, creep in self.bias_creep.items():
            self.bias[leg] = [b + c * dt for b, c in zip(self.bias[leg], creep)]
        out = {}
        for leg, offset in (("left_leg", 0.0), ("right_leg", math.pi)):
            swing = amp * math.sin(self.phase + offset)
            swing_rate = amp * 2 * math.pi * hz * math.cos(self.phase + offset)
            # world <- sensor: heading about up (a right turn is clockwise from above), thigh swing about x, mount.
            yaw_m = rot("z", -self.heading)
            r = mul(yaw_m, mul(rot("x", swing), MOUNT[leg]))
            w_world = [0.0, 0.0, -turn_rate]
            w_world = [w_world[i] + apply(yaw_m, [swing_rate, 0, 0])[i] for i in range(3)]
            gyro = [g + self.bias[leg][i] + self.rng.gauss(0, .5) for i, g in enumerate(apply(transpose(r), w_world))]
            # Accelerometer: "up" plus footfall jolts.
            jolt = 0.12 * abs(math.sin(self.phase * 2)) if gait else 0.0
            accel = [a + self.rng.gauss(0, .01 + jolt * .3) for a in apply(transpose(r), [0, 0, 0.43])]
            out[leg] = (gyro, accel)
        return out


def session_take(turn_deg=90.0):
    body, polled = Body(), {"t_ms": [], "buttons": []}
    imu = {leg: {"gyro_dps": {"t_ms": [], "x": [], "y": [], "z": []}, "accel_g": {"t_ms": [], "x": [], "y": [], "z": []}}
           for leg in ("left_leg", "right_leg")}
    wins = walk_calibration.windows()
    t = 0.0
    while t < walk_calibration.TOTAL_S * 1000:
        key, start, end = next(w for w in wins if w[1] <= t < w[2]) if t < wins[-1][2] else wins[-1]
        gait = key if key in GAIT else None
        rate = turn_deg / 2.0 if key == "turn" and t - start < 2000 else 0.0
        readings = body.step(0.01, gait, rate)
        for leg, (gyro, accel) in readings.items():
            for name, vec in (("gyro_dps", gyro), ("accel_g", accel)):
                s = imu[leg][name]; s["t_ms"].append(t)
                for c, k in enumerate("xyz"): s[k].append(vec[c])
        polled["t_ms"].append(t); polled["buttons"].append(["zl"] if t > 1500 else [])
        t += 10.0
    return {"imu": imu, "polled": {"right": polled}, "markers_ms": {"start": 0.0}}


def test_guided_walk_setup_measures_pace_turn_and_gate():
    result = walk_calibration.analyze(session_take())
    assert result["ok"], result["problems"]
    assert result["gate"] == {"controller": "right", "button": "zl"}
    assert abs(result["measured"]["turn_deg"] - 90) < 15
    assert set(result["legs"]) == {"left_leg", "right_leg"}
    assert 0.3 < result["walk_push"] < 0.9 and result["brisk_dps"] > result["floor_dps"] * 3


def test_a_missing_turn_is_reported():
    result = walk_calibration.analyze(session_take(turn_deg=0.0))
    assert not result["ok"] and any("quarter turn" in p for p in result["problems"])


def walking_engine():
    profile = {"filtering": {"alpha": 1}, "gestures": [], "macros": [], "mappings": [
        {"id": "move", "source": {"type": "stick", "controller": "left", "stick": "right", "deadzone": 0.1},
         "output": {"control": "left_stick"}}]}
    walk_calibration.apply_profile(profile, walk_calibration.analyze(session_take()), "synthetic.json")
    return MappingEngine(profile, NullVirtualGamepad(), DiagnosticsService())


def run(engine, body, seconds, gait=None, turn_rate=0.0, gate=True, stick=(0.0, 0.0)):
    clock = int(body.t * 1e9) + 1
    for _ in range(int(seconds / 0.01)):
        readings = body.step(0.01, gait, turn_rate); clock += 10_000_000
        for leg, (gyro, accel) in readings.items():
            engine.process(SensorSample(hand=Hand(leg), timestamp_ns=clock, gyro_dps=Vector3(*gyro), acceleration_g=Vector3(*accel)))
        engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=clock, buttons=frozenset({"zl"}) if gate else frozenset(),
                                    acceleration_g=Vector3(0, .43, 0)))
        engine.process(SensorSample(hand=Hand.LEFT, timestamp_ns=clock, stick2_x=stick[0], stick2_y=stick[1],
                                    acceleration_g=Vector3(0, .43, 0)))
    return engine.state.left_stick


def test_walking_pushes_forward_then_follows_your_turns():
    engine, body = walking_engine(), Body(seed=11)
    run(engine, body, 2.0, gate=False)                 # settle
    x, y = run(engine, body, 3.0, "walk")
    assert y > 0.3 and abs(x) < 0.12                  # facing the way you pressed: straight ahead
    x, y = run(engine, body, 2.0, "walk", turn_rate=45.0)  # walk a quarter turn round to the right
    x, y = run(engine, body, 1.5, "walk")
    assert x > 0.3 and abs(y) < 0.15
    x, y = run(engine, body, 2.0)                     # stop
    assert math.hypot(x, y) < 0.05


def test_turning_on_the_spot_is_not_walking_and_the_plain_stick_still_works():
    engine, body = walking_engine(), Body(seed=12)
    run(engine, body, 2.0, gate=False)
    x, y = run(engine, body, 2.0, turn_rate=60.0)
    assert math.hypot(x, y) < 0.1
    x, y = run(engine, body, 1.0, stick=(0.9, 0.0))    # gate held, standing: the Joy-Con stick still moves you
    assert x > 0.8
    x, y = run(engine, body, 2.0, "walk", gate=False)  # walking without the button does nothing
    assert math.hypot(x, y) < 0.01


def test_heading_holds_steady_over_a_long_straight_walk():
    engine, body = walking_engine(), Body(seed=13)
    run(engine, body, 2.0, gate=False)
    run(engine, body, 20.0, "brisk")
    state = next(iter(engine.walk_states.values()))
    assert abs(state.heading) < 10 and state.pace > 0.8


def march_take(bias_creep):
    """The Walk straight test, performed by a body whose pocket gyros warm up (bias creeps) as it marches."""
    body, polled = Body(seed=5, bias_creep=bias_creep), {"t_ms": [], "buttons": []}
    imu = {leg: {"gyro_dps": {"t_ms": [], "x": [], "y": [], "z": []}, "accel_g": {"t_ms": [], "x": [], "y": [], "z": []}}
           for leg in ("left_leg", "right_leg")}
    wins = walk_straight_test.windows()
    t = 0.0
    while t < walk_straight_test.TOTAL_S * 1000:
        key = next((k for k, s, e in wins if s <= t < e), "still")
        for leg, (gyro, accel) in body.step(0.01, "walk" if key == "march" else None).items():
            for name, vec in (("gyro_dps", gyro), ("accel_g", accel)):
                st = imu[leg][name]; st["t_ms"].append(t)
                for c, k in enumerate("xyz"): st[k].append(vec[c])
        polled["t_ms"].append(t); polled["buttons"].append(["zl"]); t += 10.0
    return {"imu": imu, "polled": {"right": polled}, "markers_ms": {"start": 0.0}}


def test_straight_test_measures_drift_and_scores_each_helper():
    profile = {"mappings": []}
    walk_calibration.apply_profile(profile, walk_calibration.analyze(session_take()), "synthetic.json")
    result = walk_straight_test.analyze(march_take({"left_leg": [0.02, 0.01, 0.0], "right_leg": [0.0, 0.02, 0.01]}), profile)
    assert result["ok"], result["problems"]
    legs, v = result["legs"], result["variants"]
    assert set(legs) == {"left_leg", "right_leg"} and all(leg["steps"] > 25 for leg in legs.values())
    assert all(abs(leg["drift_deg_min"]) > 3 for leg in legs.values())     # the creeping bias shows up as drift
    assert v["latched"]["rms_deg"] == 0.0
    assert v["rezero"]["rms_deg"] < v["none"]["rms_deg"]                    # the mid-march pause re-zeroes the bias
    assert v["combo"]["rms_deg"] < v["none"]["rms_deg"] and v["combo"]["rms_deg"] < 3
    assert result["best"] not in {"latched", "current"}
    assert "Walk straight test" in walk_straight_test.summary(result)
    walk_straight_test.apply_profile(profile, result, "march.json")
    assert profile["mappings"][0]["source"]["walk_straight_test"]["best"] == result["best"]


def test_with_every_heading_helper_on_a_deliberate_turn_still_steers():
    engine, body = walking_engine(), Body(seed=11)
    engine.profile["mappings"][-1]["source"].update(straight_deadband_deg=8.0, straight_pull_dps=2.0,
                                                     stride_heading=True, still_rezero_s=1.0)
    run(engine, body, 2.0, gate=False)
    x, y = run(engine, body, 3.0, "walk")
    assert y > 0.3 and abs(x) < 0.05                  # dead ahead
    run(engine, body, 2.0, "walk", turn_rate=45.0)
    x, y = run(engine, body, 2.5, "walk")             # a stride or two later the stick follows the quarter turn
    assert x > 0.3 and abs(y) < 0.2


def test_throttle_mode_keeps_the_latched_direction_through_a_turn():
    engine, body = walking_engine(), Body(seed=11)
    engine.profile["mappings"][-1]["source"]["direction"] = "latched"
    run(engine, body, 2.0, gate=False)
    run(engine, body, 2.0, "walk", turn_rate=45.0)
    x, y = run(engine, body, 1.5, "walk")
    assert y > 0.3 and x == 0.0


def direction_take(seed=7):
    """The march & turn setup performed by the synthetic walker (marching = the walk gait, on the spot)."""
    from joymoco import walk_direction_setup as wd
    body, polled = Body(seed=seed), {"t_ms": [], "buttons": []}
    imu = {leg: {"gyro_dps": {"t_ms": [], "x": [], "y": [], "z": []}, "accel_g": {"t_ms": [], "x": [], "y": [], "z": []}}
           for leg in ("left_leg", "right_leg")}
    wins = wd.windows()
    t = 0.0
    while t < wd.TOTAL_S * 1000:
        key, start, end = next(((k, s, e) for k, s, e in wins if s <= t < e), wins[-1])
        gait = {"march": "walk", "brisk": "brisk", "march_turn": "walk", "march_right": "walk"}.get(key)
        rate = 0.0
        if key == "turn_right" and t - start < 2000: rate = 45.0
        if key == "turn_back" and t - start < 2000: rate = -45.0
        if key == "march_turn" and t - start < 9000: rate = 10.0
        for leg, (gyro, accel) in body.step(0.01, gait, rate).items():
            for name, vec in (("gyro_dps", gyro), ("accel_g", accel)):
                st = imu[leg][name]; st["t_ms"].append(t)
                for c, k in enumerate("xyz"): st[k].append(vec[c])
        polled["t_ms"].append(t); polled["buttons"].append(["zl"] if t > 1500 else []); t += 10.0
    return {"imu": imu, "polled": {"right": polled}, "markers_ms": {"start": 0.0}}


def test_march_and_turn_setup_calibrates_direction_against_known_turns():
    from joymoco import walk_direction_setup as wd
    result = wd.analyze(direction_take())
    assert result["ok"], result["problems"]
    assert result["gate"] == {"controller": "right", "button": "zl"}
    assert result["errors"]["straight"] < 8 and result["errors"]["in_motion"] < 12 and result["errors"]["rest"] < 8
    assert set(result["compare"]) == {"thigh", "classic"}
    for leg in result["legs"].values():
        assert {"up", "lateral", "sign", "gain", "weight"} <= set(leg) or result["model"] == "classic"
        assert 0.6 < leg["gain"] < 1.6
    profile = {"mappings": [], "gestures": [], "macros": [], "filtering": {"alpha": 1}}
    profile["mappings"].append({"id": "move", "source": {"type": "stick", "controller": "left", "stick": "right",
                                                          "deadzone": 0.1}, "output": {"control": "left_stick"}})
    wd.apply_profile(profile, result, "synthetic.json")
    source = profile["mappings"][-1]["source"]
    assert source["walk_calibration"]["setup"] == "march & turn" and source["stride_heading"] is False
    engine, body = MappingEngine(profile, NullVirtualGamepad(), DiagnosticsService()), Body(seed=11)
    run(engine, body, 2.0, gate=False)
    x, y = run(engine, body, 3.0, "walk")
    assert y > 0.3 and abs(x) < 0.12
    run(engine, body, 2.0, "walk", turn_rate=45.0)
    x, y = run(engine, body, 1.5, "walk")
    assert x > 0.3 and abs(y) < 0.15
    assert "Walk direction set up" in wd.summary(result)
