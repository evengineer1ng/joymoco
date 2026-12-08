import math
import random

from joymoco.imu_calibration import (CAL_STEPS, PLACE_S, RECORD_S, calibration_record, find_stills, fit, integrate,
                                     rotation_angle_deg, step_at)

TRUE_SCALE = (1.22, 1.31, 1.18)       # the reading is this much too low on each axis
BIAS = (1.5, -0.8, 0.4)               # deg/s
ACCEL_GAIN = 0.41                     # the reading at 1 g


def qmul(a, b):
    w1, x1, y1, z1 = a; w2, x2, y2, z2 = b
    return (w1 * w2 - x1 * x2 - y1 * y2 - z1 * z2, w1 * x2 + x1 * w2 + y1 * z2 - z1 * y2,
            w1 * y2 - x1 * z2 + y1 * w2 + z1 * x2, w1 * z2 + x1 * y2 - y1 * x2 + z1 * w2)


def body_gravity(q):
    w, x, y, z = q
    r = qmul(qmul((w, -x, -y, -z), (0, 0, 0, -1)), q)
    return r[1], r[2], r[3]


def simulate(turns=((0, 90), (2, 90), (1, 90), (0, 90), (2, 90), (1, 90)), turn_s=2.4, still_s=2.5,
             rate_hz=67, jitter_ms=6.0, drop=0.08, noise_dps=0.6, seed=3, move_during_still=False):
    """A controller put through the routine; returns a take dict (only the parts fit() reads)."""
    rnd = random.Random(seed)
    segments = [("still", None, still_s)]
    for axis, deg in turns: segments += [("turn", (axis, deg), turn_s), ("still", None, still_s)]
    dt = 0.001
    q, t = (1.0, 0.0, 0.0, 0.0), 0.0
    truth = []                                     # (t, true rates deg/s, q)
    for kind, spec, seconds in segments:
        for i in range(int(seconds / dt)):
            w = [0.0, 0.0, 0.0]
            if kind == "turn":
                axis, deg = spec
                u = i * dt / seconds               # smooth bell profile, integrates to deg
                w[axis] = deg / seconds * (1 - math.cos(2 * math.pi * u))
            elif move_during_still and t > 6 and t < 6.4:
                w[0] = 40.0
            n = math.radians(math.sqrt(sum(v * v for v in w)))
            if n > 0:
                a = n * dt; s = math.sin(a / 2) / n
                q = qmul(q, (math.cos(a / 2), *(math.radians(v) * s for v in w)))
            truth.append((t, w, q)); t += dt
    tms, gx, gy, gz, ax, ay, az = [], [], [], [], [], [], []
    period = 1000 / rate_hz
    sample_t = 0.0
    while sample_t < t * 1000 - 1:
        idx = min(len(truth) - 1, int(sample_t))
        _, w, qq = truth[idx]
        if rnd.random() > drop:
            stamp = sample_t + rnd.uniform(-jitter_ms, jitter_ms)
            if not tms or stamp > tms[-1]:
                tms.append(stamp)
                gx.append(w[0] / TRUE_SCALE[0] + BIAS[0] + rnd.gauss(0, noise_dps))
                gy.append(w[1] / TRUE_SCALE[1] + BIAS[1] + rnd.gauss(0, noise_dps))
                gz.append(w[2] / TRUE_SCALE[2] + BIAS[2] + rnd.gauss(0, noise_dps))
                g = body_gravity(qq)
                ax.append(g[0] * ACCEL_GAIN + rnd.gauss(0, .004)); ay.append(g[1] * ACCEL_GAIN + rnd.gauss(0, .004))
                az.append(g[2] * ACCEL_GAIN + rnd.gauss(0, .004))
        sample_t += period
    stream = lambda x, y, z: {"t_ms": tms, "hw_ms": tms, "x": x, "y": y, "z": z}
    return {"imu": {"right": {"gyro_dps": stream(gx, gy, gz), "accel_g": stream(ax, ay, az)}}}


def test_fit_recovers_the_gyro_scale_bias_and_accel_scale():
    result = fit(simulate(), "right")
    assert result["ok"], result["problems"]
    for axis, true in zip("xyz", TRUE_SCALE):
        assert abs(result["gyro_scale"][axis] - true) / true < 0.03, (axis, result["gyro_scale"])
    for axis, true in zip("xyz", BIAS):
        assert abs(result["gyro_bias_dps"][axis] - true) < 0.2
    assert abs(result["accel_scale"] - 1 / ACCEL_GAIN) < 0.05
    assert result["rms_error_before_deg"] > 10 and result["rms_error_after_deg"] < 2
    assert result["stills"] == 7 and len(result["turns"]) == 6


def test_an_unscaled_gyro_fits_to_one():
    global TRUE_SCALE
    saved, TRUE_SCALE = TRUE_SCALE, (1.0, 1.0, 1.0)
    try:
        result = fit(simulate(seed=9), "right")
    finally:
        TRUE_SCALE = saved
    assert result["ok"] and all(abs(v - 1) < 0.03 for v in result["gyro_scale"].values())


def test_skipped_turns_are_reported_not_trusted():
    result = fit(simulate(turns=((0, 90), (0, -90))), "right")
    assert not result["ok"]
    assert any("turns" in p or "axis" in p for p in result["problems"])


def test_moving_during_a_still_step_is_caught():
    result = fit(simulate(move_during_still=True), "right")
    # either the bump splits/spoils a still, or the turns no longer agree with gravity: never silently "ok"
    # with a wrong answer
    if result["ok"]:
        assert all(abs(result["gyro_scale"][a] - t) / t < 0.05 for a, t in zip("xyz", TRUE_SCALE))


def test_no_stream_for_that_hand():
    assert fit({"imu": {}}, "left")["problems"]


def test_routine_schedule():
    assert CAL_STEPS[0][0] == "place" and CAL_STEPS[-1][0] == "still"
    assert sum(1 for k, _, _ in CAL_STEPS if k == "turn") == 6
    assert step_at(0)[1] == "place" and step_at(PLACE_S + 0.1)[1] == "still"
    assert step_at(PLACE_S + RECORD_S + 1)[0] == -1
    assert 30 < RECORD_S < 45


def test_integrate_and_record_helpers():
    times = [i * 10.0 for i in range(101)]               # 1 s at 90 deg/s about x
    q = integrate(times, [(90.0, 0.0, 0.0)] * 101)
    assert abs(rotation_angle_deg(q) - 90) < 0.01
    rec = calibration_record(fit(simulate(), "right"), "x.json")
    assert rec["take"] == "x.json" and set(rec["gyro_scale"]) == {"x", "y", "z"} and "note" in rec


def test_find_stills_ignores_short_pauses():
    times = [i * 15.0 for i in range(200)]
    gyro = [(0.0, 0.0, 0.0)] * 50 + [(50.0, 0.0, 0.0)] * 40 + [(0.0, 0.0, 0.0)] * 20 + [(50.0, 0, 0)] * 40 + [(0.0, 0, 0)] * 50
    accel = [(0.0, 0.0, 0.41)] * 200
    stills = find_stills(times, gyro, times, accel)
    assert len(stills) == 2                              # the 0.3 s pause in the middle is not a pose
