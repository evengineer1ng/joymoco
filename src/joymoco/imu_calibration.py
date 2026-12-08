"""Guided IMU calibration: the true gyro scale (per axis), gyro bias and accelerometer scale of one controller.

The routine (CAL_STEPS) puts the controller through four still poses joined by slow 90-degree turns:

    flat (face up) -> on its long side -> standing on its end -> flat again        (twice)

Each turn is about a different body axis (long, face-normal, short), and each changes where gravity points in the
controller's frame. The accelerometer's *direction* at rest needs no scale, so it is the reference: between two
still poses, the gyro (bias removed, times a per-axis scale) must rotate the first gravity direction onto the
second. fit() finds the per-axis scale that does that best. Slow turns matter: dropped reports then cost almost
nothing, so the scale is not confused with dropouts the way a fast swing's would be.

Pure Python (no numpy) so it adds no dependency; the Take Lab tab runs it on a recorded calibration take.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime

# key, instruction, seconds. "still" steps are where the controller must not move.
CAL_STEPS = (
    ("place", "Lay the {HAND} Joy-Con flat on the table, buttons up. Hands off.", 4.0),
    ("still", "Keep it still…", 3.0),
    ("turn", "Slowly roll it onto its long side (rail edge down or up)", 3.5),
    ("still", "Hands off — keep it still on its side", 2.5),
    ("turn", "Slowly stand it up on its end", 3.5),
    ("still", "Hands off — keep it still on its end", 2.5),
    ("turn", "Slowly lay it back down flat, buttons up", 3.5),
    ("still", "Hands off — keep it still", 2.5),
    ("turn", "Again: slowly roll it onto its long side", 3.5),
    ("still", "Hands off — keep it still on its side", 2.5),
    ("turn", "Slowly stand it up on its end", 3.5),
    ("still", "Hands off — keep it still on its end", 2.5),
    ("turn", "Slowly lay it back down flat", 3.5),
    ("still", "Hands off — keep it still", 2.5),
)
PLACE_S = CAL_STEPS[0][2]
RECORD_S = sum(s for _, _, s in CAL_STEPS[1:])


def step_at(elapsed_s: float) -> tuple[int, str, str, float]:
    """(index, key, text, seconds left in the step) for a time since the routine started; index -1 when done."""
    t = 0.0
    for index, (key, text, seconds) in enumerate(CAL_STEPS):
        if elapsed_s < t + seconds: return index, key, text, t + seconds - elapsed_s
        t += seconds
    return -1, "done", "Done.", 0.0


# ------------------------------------------------------------------------------------------------------------
# small vector / quaternion helpers

def _norm(v): return math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])


def _angle_deg(u, v):
    nu, nv = _norm(u), _norm(v)
    if nu == 0 or nv == 0: return 180.0
    c = (u[0] * v[0] + u[1] * v[1] + u[2] * v[2]) / (nu * nv)
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


def _qmul(a, b):
    w1, x1, y1, z1 = a; w2, x2, y2, z2 = b
    return (w1 * w2 - x1 * x2 - y1 * y2 - z1 * z2, w1 * x2 + x1 * w2 + y1 * z2 - z1 * y2,
            w1 * y2 - x1 * z2 + y1 * w2 + z1 * x2, w1 * z2 + x1 * y2 - y1 * x2 + z1 * w2)


def _rotate_inverse(q, v):
    """v expressed in the frame q rotated into: R(q)^T v."""
    w, x, y, z = q
    qc = (w, -x, -y, -z)
    r = _qmul(_qmul(qc, (0.0, v[0], v[1], v[2])), q)
    return r[1], r[2], r[3]


def integrate(times_ms, rates_dps, scale=(1.0, 1.0, 1.0), bias=(0.0, 0.0, 0.0)):
    """Body-frame rotation over a stretch of gyro reports (trapezoid rule on the corrected rates)."""
    q = (1.0, 0.0, 0.0, 0.0)
    for i in range(1, len(times_ms)):
        dt = (times_ms[i] - times_ms[i - 1]) / 1000.0
        if dt <= 0: continue
        w = [math.radians(((rates_dps[i - 1][a] + rates_dps[i][a]) / 2 - bias[a]) * scale[a]) for a in range(3)]
        n = _norm(w)
        angle = n * dt
        if angle <= 0: continue
        s = math.sin(angle / 2) / n
        q = _qmul(q, (math.cos(angle / 2), w[0] * s, w[1] * s, w[2] * s))
    return q


def rotation_angle_deg(q) -> float:
    return math.degrees(2 * math.acos(max(-1.0, min(1.0, abs(q[0])))))


# ------------------------------------------------------------------------------------------------------------
# segmentation and fit


@dataclass
class Still:
    i0: int
    i1: int          # inclusive gyro indices
    t0: float
    t1: float
    gravity: tuple   # mean accelerometer reading (raw units)
    t_mid: float = 0.0   # middle of the accelerometer window the gravity came from


def _quiet_level(gyro):
    """(bias, noise) from the quietest tenth of the readings: what 'not moving' looks like for this sensor."""
    ranked = sorted(gyro, key=_norm)[: max(5, len(gyro) // 10)]
    bias = tuple(sorted(r[k] for r in ranked)[len(ranked) // 2] for k in range(3))
    spread = sorted(_norm(tuple(r[k] - bias[k] for k in range(3))) for r in gyro)[: max(5, len(gyro) // 5)]
    return bias, spread[len(spread) // 2]


def find_stills(times_ms, gyro, accel_times_ms, accel, *, rate_dps=None, min_s=0.6, accel_jitter_g=0.03):
    """Stretches where the controller rests (gyro within a few noise levels of its bias for at least min_s,
    accelerometer steady). The threshold follows the sensor's own noise, so the slow start and end of a turn
    are not mistaken for rest."""
    if not gyro: return []
    bias, noise = _quiet_level(gyro)
    limit = rate_dps if rate_dps is not None else max(2.5, 5 * noise)
    stills, start = [], None
    for i, g in enumerate(gyro):
        quiet = _norm(tuple(g[k] - bias[k] for k in range(3))) <= limit
        if quiet and start is None: start = i
        if (not quiet or i == len(gyro) - 1) and start is not None:
            end = i if quiet else i - 1
            if times_ms[end] - times_ms[start] >= min_s * 1000:
                # trim 100 ms off both ends (hands leaving / arriving)
                t0, t1 = times_ms[start] + 100, times_ms[end] - 100
                window = [a for t, a in zip(accel_times_ms, accel) if t0 <= t <= t1]
                if len(window) >= 5:
                    mean = tuple(sum(a[k] for a in window) / len(window) for k in range(3))
                    spread = max(_norm(tuple(a[k] - mean[k] for k in range(3))) for a in window)
                    if spread <= max(accel_jitter_g, 0.08 * _norm(mean)):
                        stills.append(Still(start, end, times_ms[start], times_ms[end], mean, (t0 + t1) / 2))
            start = None
    return stills


def _nelder_mead(f, x0, step=0.15, iterations=250, tolerance=1e-6):
    n = len(x0)
    simplex = [list(x0)] + [[x0[j] + (step if j == i else 0.0) for j in range(n)] for i in range(n)]
    values = [f(p) for p in simplex]
    for _ in range(iterations):
        order = sorted(range(n + 1), key=values.__getitem__)
        simplex, values = [simplex[i] for i in order], [values[i] for i in order]
        if abs(values[-1] - values[0]) < tolerance: break
        centroid = [sum(p[j] for p in simplex[:-1]) / n for j in range(n)]
        def towards(c): return [centroid[j] + c * (simplex[-1][j] - centroid[j]) for j in range(n)]
        reflected = towards(-1.0); fr = f(reflected)
        if fr < values[0]:
            expanded = towards(-2.0); fe = f(expanded)
            simplex[-1], values[-1] = (expanded, fe) if fe < fr else (reflected, fr)
        elif fr < values[-2]:
            simplex[-1], values[-1] = reflected, fr
        else:
            contracted = towards(0.5); fc = f(contracted)
            if fc < values[-1]:
                simplex[-1], values[-1] = contracted, fc
            else:
                best = simplex[0]
                simplex = [best] + [[best[j] + 0.5 * (p[j] - best[j]) for j in range(n)] for p in simplex[1:]]
                values = [values[0]] + [f(p) for p in simplex[1:]]
    i = min(range(n + 1), key=values.__getitem__)
    return simplex[i], values[i]


def fit(take: dict, hand: str) -> dict:
    """Fit gyro scale/bias and accelerometer scale from a recorded calibration take."""
    result = {"hand": hand, "ok": False, "problems": []}
    imu = take.get("imu", {}).get(hand)
    if not imu:
        result["problems"].append(f"the take has no raw IMU stream for {hand}"); return result
    G, A = imu["gyro_dps"], imu["accel_g"]
    tg = G["hw_ms"] if G.get("hw_ms") and all(v is not None for v in G["hw_ms"]) else G["t_ms"]
    ta = A["hw_ms"] if A.get("hw_ms") and all(v is not None for v in A["hw_ms"]) else A["t_ms"]
    gyro = list(zip(G["x"], G["y"], G["z"]))
    accel = list(zip(A["x"], A["y"], A["z"]))
    stills = find_stills(tg, gyro, ta, accel)
    result["stills"] = len(stills)
    if len(stills) < 3:
        result["problems"].append(f"found {len(stills)} still poses (need at least 3, the routine has 7) — keep "
                                  "your hands off during the 'keep it still' steps")
        return result
    # bias: the average reading over every still stretch
    still_rates = [gyro[i] for s in stills for i in range(s.i0, s.i1 + 1)]
    bias = tuple(sum(r[k] for r in still_rates) / len(still_rates) for k in range(3))
    noise = math.sqrt(sum(_norm(tuple(r[k] - bias[k] for k in range(3))) ** 2 for r in still_rates) / len(still_rates))
    rest = [_norm(s.gravity) for s in stills]
    accel_rest = sum(rest) / len(rest)

    transitions = []
    for a, b in zip(stills, stills[1:]):
        # from the middle of one rest to the middle of the next: the times each gravity reading stands for
        idx = [i for i in range(a.i0, b.i1 + 1) if a.t_mid <= tg[i] <= b.t_mid]
        times, rates = [tg[i] for i in idx], [gyro[i] for i in idx]
        gravity_turn = _angle_deg(a.gravity, b.gravity)
        steps = [t2 - t1 for t1, t2 in zip(times, times[1:])]
        typical = sorted(steps)[len(steps) // 2] if steps else 0
        transitions.append({"times": times, "rates": rates, "g0": a.gravity, "g1": b.gravity,
                            "gravity_turn_deg": gravity_turn, "duration_s": (times[-1] - times[0]) / 1000 if times else 0,
                            "gaps": sum(1 for d in steps if typical and d > 2.5 * typical)})
    usable = [t for t in transitions if t["gravity_turn_deg"] >= 30]
    if len(usable) < 3:
        result["problems"].append(f"only {len(usable)} turns of 30° or more between still poses (need 3) — turn it "
                                  "fully onto its side, onto its end and back flat")
        return result

    def residuals(scale):
        out = []
        for t in usable:
            q = integrate(t["times"], t["rates"], scale, bias)
            out.append(_angle_deg(_rotate_inverse(q, t["g0"]), t["g1"]))
        return out

    def cost(scale):
        if min(scale) <= 0.2 or max(scale) >= 5: return 1e9
        return sum(r * r for r in residuals(scale))

    before = residuals((1.0, 1.0, 1.0))
    best, _ = _nelder_mead(cost, [1.0, 1.0, 1.0])
    after = residuals(best)
    # how much each axis turned (scaled): an axis that barely turned is not pinned down by the fit
    exercised = [0.0, 0.0, 0.0]
    for t in usable:
        for i in range(1, len(t["times"])):
            dt = (t["times"][i] - t["times"][i - 1]) / 1000
            for k in range(3): exercised[k] += abs((t["rates"][i][k] - bias[k]) * best[k]) * dt
    result.update({
        "gyro_scale": {"x": round(best[0], 4), "y": round(best[1], 4), "z": round(best[2], 4)},
        "gyro_bias_dps": {"x": round(bias[0], 3), "y": round(bias[1], 3), "z": round(bias[2], 3)},
        "gyro_noise_dps": round(noise, 3),
        "accel_rest_reading": round(accel_rest, 4),
        "accel_scale": round(1.0 / accel_rest, 4) if accel_rest > 0 else None,
        "turns": [{"gravity_turn_deg": round(t["gravity_turn_deg"], 1), "duration_s": round(t["duration_s"], 2),
                   "gaps": t["gaps"], "error_before_deg": round(e0, 2), "error_after_deg": round(e1, 2)}
                  for t, e0, e1 in zip(usable, before, after)],
        "axis_turned_deg": {axis: round(v, 1) for axis, v in zip("xyz", exercised)},
        "rms_error_before_deg": round(math.sqrt(sum(e * e for e in before) / len(before)), 2),
        "rms_error_after_deg": round(math.sqrt(sum(e * e for e in after) / len(after)), 2),
    })
    for axis, turned in result["axis_turned_deg"].items():
        if turned < 60: result["problems"].append(f"the {axis.upper()} axis only turned {turned:.0f}° in total, so its "
                                                  "scale is not reliable — follow each turn fully")
    if result["rms_error_after_deg"] > 3.0:
        result["problems"].append(f"the turns still disagree with gravity by {result['rms_error_after_deg']:.1f}° "
                                  "RMS after fitting — it may have moved during a 'still' step, or turned too fast")
    if any(abs(s - 1) > 0.6 for s in best):
        result["problems"].append("a fitted gyro scale is far from 1 — check the take before using it")
    result["ok"] = not result["problems"]
    return result


def calibration_record(result: dict, take_file: str = "") -> dict:
    """What is stored per controller in imu-calibration.json (and copied into later takes)."""
    keys = ("gyro_scale", "gyro_bias_dps", "gyro_noise_dps", "accel_scale", "accel_rest_reading",
            "rms_error_before_deg", "rms_error_after_deg", "axis_turned_deg")
    record = {key: result[key] for key in keys if key in result}
    record["created"] = datetime.now().astimezone().isoformat(timespec="seconds")
    record["take"] = take_file
    record["note"] = ("true rate = (reading - gyro_bias_dps) * gyro_scale per axis; acceleration in g = reading * "
                      "accel_scale")
    return record
