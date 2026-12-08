"""Guided aim calibration: learn how *you* point the right Joy-Con, for a gyro_aim mapping.

Take Lab's "Guided aim calibration" walks through AIM_STEPS with a big on-screen prompt and a rumble at every step
change; nothing needs pressing. The right Joy-Con is recorded the whole time and, because the app scheduled every
step, it knows exactly which stretch was "aim right", "aim up" or "hold still". From that it measures:

- yaw sign (aiming right must read +; yaw is rotation about gravity, so it needs no axis and suits any grip),
- the pitch axis as a measured local vector, signed so aiming up reads + (leveled against gravity at runtime, so a
  different grip or a canted wrist still pitches correctly),
- how far the hand turns from screen center to the right/top edge (a starting sensitivity),
- resting tremor (the tightening threshold).

Pure Python, no Tk: Take Lab runs it, tests drive it with synthetic recordings.
"""
from __future__ import annotations

import math
from statistics import median

# (key, prompt, seconds). "get" = getting ready (not analyzed), "still" = hold on the center.
_SWEEPS = (("right", "Slowly aim RIGHT  →  to the right edge of the screen", 1.8),
           ("back", "…and back to the CENTER", 1.8),
           ("up", "Slowly aim UP  ↑  to the top edge of the screen", 1.8),
           ("back", "…and back to the CENTER", 1.8))
AIM_STEPS = tuple(
    [("get", "Point the right Joy-Con at the CENTER of the screen, the way you'd aim a gun", 5.0),
     ("still", "Hold steady on the CENTER", 2.5)] + list(_SWEEPS) * 3 + [("still", "Hold steady on the CENTER", 2.0)])
TOTAL_S = sum(step[2] for step in AIM_STEPS)
ASSUMED_HALF_FOV_DEG = 25.0  # rough third-person aiming half-FOV; only seeds the starting sensitivity
SCREEN_ASPECT = 9 / 16       # screen height / width: the top edge is this much closer to center than the right edge


def step_at(elapsed_s: float) -> tuple[int, str, str, float]:
    """(index, key, prompt, seconds left in the step); index -1 when done."""
    t = 0.0
    for index, (key, text, seconds) in enumerate(AIM_STEPS):
        if elapsed_s < t + seconds: return index, key, text, t + seconds - elapsed_s
        t += seconds
    return -1, "done", "Done.", 0.0


def windows() -> list[tuple[str, float, float]]:
    """(key, start_ms, end_ms) for every step, relative to the recording start."""
    out, t = [], 0.0
    for key, _, seconds in AIM_STEPS:
        out.append((key, t * 1000, (t + seconds) * 1000)); t += seconds
    return out


def _unit(v):
    n = math.sqrt(sum(c * c for c in v))
    return [c / n for c in v] if n > 1e-9 else None


def _dot(a, b): return sum(x * y for x, y in zip(a, b))


def _hand_series(take: dict, hand: str):
    imu = take.get("imu", {}).get(hand, {})
    g, a = imu.get("gyro_dps"), imu.get("accel_g")
    if not g or not a or not g["x"] or not a["x"]: return None
    origin = (take.get("markers_ms") or {}).get("start") or 0.0
    gt = [t - origin for t in g["t_ms"]]; at = [t - origin for t in a["t_ms"]]
    return gt, list(zip(g["x"], g["y"], g["z"])), at, list(zip(a["x"], a["y"], a["z"]))


def _in(times, start, end, trim_ms=0.0):
    return [i for i, t in enumerate(times) if start + trim_ms <= t < end]


def _analyze_hand(series, wins) -> dict | None:
    gt, gyro, at, accel = series
    still = [i for k, s, e in wins if k == "still" for i in _in(gt, s, e, 400)]
    still_acc = [i for k, s, e in wins if k == "still" for i in _in(at, s, e, 400)]
    if len(still) < 20 or len(still_acc) < 10: return None
    bias = [median(gyro[i][c] for i in still) for c in range(3)]
    gravity_ref = _unit([sum(accel[i][c] for i in still_acc) / len(still_acc) for c in range(3)])
    if gravity_ref is None: return None
    # Tremor = the steadier "hold steady" window: the first one follows getting into position and may still be settling.
    def rms(idx): return math.sqrt(sum(sum((gyro[i][c] - bias[c]) ** 2 for c in range(3)) for i in idx) / len(idx))
    still_windows = [w for w in ([i for i in _in(gt, s, e, 400)] for k, s, e in wins if k == "still") if len(w) >= 10]
    tremor = min(rms(w) for w in still_windows) if still_windows else rms(still)
    # Gravity at each gyro reading: accelerometer averaged over ±40 ms (slow aiming = accel ≈ gravity).
    j0 = 0
    def gravity_at(t):
        nonlocal j0
        while j0 < len(at) and at[j0] < t - 40: j0 += 1
        j = j0; acc = [0.0, 0.0, 0.0]; n = 0
        while j < len(at) and at[j] <= t + 40:
            for c in range(3): acc[c] += accel[j][c]
            j += 1; n += 1
        return (_unit(acc) if n else None) or gravity_ref
    n = len(gt)
    dt = [max(0.0, min(0.05, (gt[i + 1] - gt[i]) / 1000)) for i in range(n - 1)] + [0.0]
    yaw, rest = [0.0] * n, [[0.0, 0.0, 0.0]] * n
    for i in range(n):
        w = [gyro[i][c] - bias[c] for c in range(3)]; g = gravity_at(gt[i])
        yaw[i] = _dot(w, g); rest[i] = [w[c] - yaw[i] * g[c] for c in range(3)]
    def idx(key): return [i for k, s, e in wins if k == key for i in _in(gt, s, e)]
    right_i, up_i = idx("right"), idx("up")
    reps_right = sum(1 for k, *_ in wins if k == "right")
    reps_up = sum(1 for k, *_ in wins if k == "up")
    yaw_right = sum(yaw[i] * dt[i] for i in right_i)
    # Pitch axis: principal direction of the non-yaw rotation over the up-and-back sweeps.
    pitch_i = [i for n, (k, s, e) in enumerate(wins)
               if k == "up" or (k == "back" and n and wins[n - 1][0] == "up") for i in _in(gt, s, e)]
    vecs = [rest[i] for i in pitch_i] or [rest[i] for i in up_i]
    axis = None
    if len(vecs) > 10:
        cov = [[sum(v[a] * v[b] for v in vecs) for b in range(3)] for a in range(3)]
        # Start from the strongest column, never a fixed axis: a start orthogonal to the answer would never leave it.
        axis = _unit(max(cov, key=lambda col: _dot(col, col))) or [1.0, 0.0, 0.0]
        for _ in range(60): axis = _unit([_dot(cov[r], axis) for r in range(3)]) or axis
    pitch_up = sum(_dot(rest[i], axis) * dt[i] for i in up_i) if axis else 0.0
    if axis and pitch_up < 0: axis, pitch_up = [-c for c in axis], -pitch_up
    pitch_in_right = sum(_dot(rest[i], axis) * dt[i] for i in right_i) if axis else 0.0
    yaw_in_up = sum(yaw[i] * dt[i] for i in up_i)
    # Per-sweep angles, then the median: one hesitant or overshot sweep can't skew the result.
    right_sweeps = [abs(sum(yaw[i] * dt[i] for i in _in(gt, s, e))) for k, s, e in wins if k == "right"]
    up_sweeps = [sum(_dot(rest[i], axis) * dt[i] for i in _in(gt, s, e)) for k, s, e in wins if k == "up"] if axis else []
    right_deg = median(right_sweeps) if right_sweeps else 0.0
    up_deg = median(up_sweeps) if up_sweeps else 0.0
    problems = []
    if right_deg < 4: problems.append(f"barely turned right ({right_deg:.1f}° per sweep)")
    if up_deg < 4 or axis is None: problems.append(f"barely aimed up ({up_deg:.1f}° per sweep)")
    if right_deg >= 4 and abs(pitch_in_right) > 0.6 * abs(yaw_right): problems.append("aiming right also pitched a lot")
    if up_deg >= 4 and abs(yaw_in_up) > 0.6 * sum(up_sweeps): problems.append("aiming up also turned sideways a lot")
    return {"invert_yaw": yaw_right < 0, "pitch": [round(c, 4) for c in axis] if axis else None,
            "right_edge_deg": round(right_deg, 1), "top_edge_deg": round(up_deg, 1), "tremor_dps": round(tremor, 2),
            "right_sweeps_deg": [round(v, 1) for v in right_sweeps], "up_sweeps_deg": [round(v, 1) for v in up_sweeps],
            "problems": problems}


def analyze(take: dict) -> dict:
    """{"ok", "problems", "invert_yaw", "pitch", "sensitivity", "tighten_dps", "measured"}, ready for apply()."""
    result = {"ok": False, "problems": []}
    series = _hand_series(take, "right")
    r = _analyze_hand(series, windows()) if series else None
    if not r:
        result["problems"].append("no steady right Joy-Con motion data in the recording"); return result
    result["problems"] = r["problems"]
    result.update(invert_yaw=r["invert_yaw"], pitch=r["pitch"],
                  measured={k: r[k] for k in ("right_edge_deg", "top_edge_deg", "tremor_dps", "right_sweeps_deg", "up_sweeps_deg")},
                  tighten_dps=round(max(1.0, min(4.0, 1.5 * r["tremor_dps"])), 2))
    if r["right_edge_deg"] >= 4:
        result["sensitivity"] = round(max(0.6, min(4.0, ASSUMED_HALF_FOV_DEG / r["right_edge_deg"])), 2)
    if r["right_edge_deg"] >= 4 and r["top_edge_deg"] >= 4:
        # Pointing at the top edge should reach the top edge, like the right edge does horizontally.
        result["vertical_scale"] = round(max(0.3, min(1.5, SCREEN_ASPECT * r["right_edge_deg"] / r["top_edge_deg"])), 2)
    result["ok"] = r["pitch"] is not None and not r["problems"]
    return result


def apply(source: dict, result: dict, take_name: str = "") -> None:
    """Write a result into a gyro_aim mapping's source: how you point replaces any guessed axes."""
    source.pop("hands", None)
    source.update(yaw="world", pitch=result["pitch"], invert_yaw=result["invert_yaw"], invert_pitch=False)
    for key in ("tighten_dps", "sensitivity", "vertical_scale"):
        if key in result: source[key] = result[key]
    source["aim_calibration"] = {"take": take_name, "measured": result.get("measured", {})}


# Guided-session interface (Take Lab runs every guided calibration through these names).
NAME, TITLE, MAPPING_TYPE, CONTROLLERS, STEPS = "aim", "Guided aim calibration", "gyro_aim", ("right",), AIM_STEPS


def summary(result: dict) -> str:
    m = result["measured"]
    return (f"Aim calibrated ✓  screen edge = {m['right_edge_deg']:.0f}° of hand turn, sensitivity "
            f"{result.get('sensitivity', '—')}, vertical {result.get('vertical_scale', '—')}. Save the profile to keep it.")
