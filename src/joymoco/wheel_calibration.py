"""Guided wheel calibration: learn how *you* hold and turn the Joy-Cons as a steering wheel, for an imu_wheel mapping.

Take Lab's "Guided wheel calibration" walks through STEPS with a big on-screen prompt and a rumble at every step
change. You hold your wheel button the whole time (whatever it arrives as: a rail button, or a rail remapped to zl/zr
in Switch2Connect) and the calibration finds it. Both Joy-Cons are recorded. Per hand it measures:

- the wheel axis as a measured local vector, signed so turning right reads + (principal axis of the turning motion),
- the level gravity direction (absolute "straight ahead": steering angle is measured against it, so it never drifts),
- resting gyro bias,
- the comfortable lock angle each way (from gravity, so it's absolute),
- whether both hands turned together (then both are averaged: a wheel is rigid, both Joy-Cons turn the same angle).

Pure Python, no Tk.
"""
from __future__ import annotations

import math
from statistics import median

_ROUND = (("right", "Turn to full RIGHT lock  ↻  (as far as is comfortable)", 2.0),
          ("hold_right", "Hold it there", 1.5),
          ("back", "Back to LEVEL", 2.0),
          ("left", "Turn to full LEFT lock  ↺", 2.0),
          ("hold_left", "Hold it there", 1.5),
          ("back", "Back to LEVEL", 2.0))
STEPS = tuple(
    [("get", "Hold both Joy-Cons like a steering wheel, facing the screen. Press and HOLD your wheel button "
             "(keep holding it until the end)", 6.0),
     ("still", "Hold the wheel LEVEL, straight ahead", 2.5)] + list(_ROUND) * 2 + [("still", "Hold LEVEL", 2.0)])
TOTAL_S = sum(step[2] for step in STEPS)
NAME, TITLE, MAPPING_TYPE, CONTROLLERS = "wheel", "Guided wheel calibration", "imu_wheel", ("left", "right")
GATE_PREFERENCE = ("sl", "sr", "zl", "zr", "capture", "minus", "home", "plus")


def step_at(elapsed_s: float) -> tuple[int, str, str, float]:
    t = 0.0
    for index, (key, text, seconds) in enumerate(STEPS):
        if elapsed_s < t + seconds: return index, key, text, t + seconds - elapsed_s
        t += seconds
    return -1, "done", "Done.", 0.0


def windows() -> list[tuple[str, float, float]]:
    out, t = [], 0.0
    for key, _, seconds in STEPS:
        out.append((key, t * 1000, (t + seconds) * 1000)); t += seconds
    return out


def _unit(v):
    n = math.sqrt(sum(c * c for c in v))
    return [c / n for c in v] if n > 1e-9 else None


def _dot(a, b): return sum(x * y for x, y in zip(a, b))


def _cross(a, b): return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def _project(v, axis):
    k = _dot(v, axis)
    return _unit([v[c] - k * axis[c] for c in range(3)])


def wheel_angle(gravity, level, axis) -> float | None:
    """Steering angle (°, + = turned right) from gravity alone: how far gravity, seen in the Joy-Con's frame, has
    rotated about the wheel axis away from its level direction. Turning the wheel by +θ rotates gravity by -θ in the
    Joy-Con's own frame, hence the minus. None when gravity is too close to the axis to tell."""
    g, l = _project(gravity, axis), _project(level, axis)
    if not g or not l: return None
    return -math.degrees(math.atan2(_dot(axis, _cross(l, g)), _dot(l, g)))


def _in(times, start, end, trim_ms=0.0):
    return [i for i, t in enumerate(times) if start + trim_ms <= t < end]


def _series(take: dict, hand: str):
    imu = take.get("imu", {}).get(hand, {})
    g, a = imu.get("gyro_dps"), imu.get("accel_g")
    if not g or not a or not g["x"] or not a["x"]: return None
    origin = (take.get("markers_ms") or {}).get("start") or 0.0
    return ([t - origin for t in g["t_ms"]], list(zip(g["x"], g["y"], g["z"])),
            [t - origin for t in a["t_ms"]], list(zip(a["x"], a["y"], a["z"])))


def _analyze_hand(series, wins) -> dict | None:
    gt, gyro, at, accel = series
    still = [i for k, s, e in wins if k == "still" for i in _in(gt, s, e, 400)]
    still_acc = [i for k, s, e in wins if k == "still" for i in _in(at, s, e, 400)]
    if len(still) < 10 or len(still_acc) < 5: return None
    bias = [median(gyro[i][c] for i in still) for c in range(3)]
    level = _unit([sum(accel[i][c] for i in still_acc) / len(still_acc) for c in range(3)])
    if not level: return None
    w = [[gyro[i][c] - bias[c] for c in range(3)] for i in range(len(gt))]
    turning = [i for k, s, e in wins if k in {"right", "left", "back"} for i in _in(gt, s, e)]
    if len(turning) < 10: return None
    cov = [[sum(w[i][a] * w[i][b] for i in turning) for b in range(3)] for a in range(3)]
    axis = _unit(max(cov, key=lambda col: _dot(col, col))) or [1.0, 0.0, 0.0]
    for _ in range(60): axis = _unit([_dot(cov[r], axis) for r in range(3)]) or axis
    dt = [max(0.0, min(0.05, (gt[i + 1] - gt[i]) / 1000)) for i in range(len(gt) - 1)] + [0.0]
    turned_right = sum(_dot(w[i], axis) * dt[i] for k, s, e in wins if k == "right" for i in _in(gt, s, e))
    if turned_right < 0: axis = [-c for c in axis]
    # Share of the turning that really was about one axis (a wobbly or twisting turn spreads across axes).
    total = sum(_dot(w[i], w[i]) for i in turning)
    on_axis = sum(_dot(w[i], axis) ** 2 for i in turning) / total if total else 0.0
    def held_angles(key):  # one median per hold, so a shallow second round can't drag the first one down
        out = []
        for k, s, e in wins:
            if k != key: continue
            vals = [v for v in (wheel_angle(accel[i], level, axis) for i in _in(at, s, e, 300)) if v is not None]
            if vals: out.append(median(vals))
        return out
    rights, lefts = held_angles("hold_right"), held_angles("hold_left")
    right_lock, left_lock = (max(rights) if rights else None), (min(lefts) if lefts else None)  # your furthest turn
    problems = []
    if abs(_dot(axis, level)) > 0.7: problems.append("the wheel was held flat/upright: hold it facing the screen")
    if on_axis < 0.6: problems.append(f"turns weren't about one axis ({on_axis:.0%}): turn like a real wheel")
    if right_lock is None or right_lock < 15: problems.append(f"barely turned right ({right_lock or 0:.0f}°)")
    if left_lock is None or left_lock > -15: problems.append(f"barely turned left ({left_lock or 0:.0f}°)")
    return {"axis": [round(c, 4) for c in axis], "level": [round(c, 4) for c in level], "bias": [round(c, 3) for c in bias],
            "right_lock_deg": round(right_lock or 0.0, 1), "left_lock_deg": round(left_lock or 0.0, 1),
            "on_axis": round(on_axis, 3), "problems": problems,
            "_t": gt, "_rate": [_dot(v, axis) for v in w], "_turning": turning}


def _correlation(a: dict, b: dict) -> float | None:
    pairs, j = [], 0
    for i in a["_turning"]:
        t = a["_t"][i]
        while j + 1 < len(b["_t"]) and b["_t"][j + 1] <= t: j += 1
        pairs.append((a["_rate"][i], b["_rate"][j]))
    if len(pairs) < 20: return None
    ma = sum(p[0] for p in pairs) / len(pairs); mb = sum(p[1] for p in pairs) / len(pairs)
    va = math.sqrt(sum((p[0] - ma) ** 2 for p in pairs)); vb = math.sqrt(sum((p[1] - mb) ** 2 for p in pairs))
    return sum((p[0] - ma) * (p[1] - mb) for p in pairs) / (va * vb) if va and vb else None


def detect_gate(take: dict) -> dict | None:
    """The button held through (almost) the whole session after the get-ready step, on either hand."""
    get_ms = STEPS[0][2] * 1000
    origin = (take.get("markers_ms") or {}).get("start") or 0.0
    best = None
    for hand, poll in take.get("polled", {}).items():
        rows = [set(b) for t, b in zip(poll.get("t_ms", []), poll.get("buttons", [])) if t - origin >= get_ms]
        if len(rows) < 20: continue
        for button in set().union(*rows):
            share = sum(button in r for r in rows) / len(rows)
            rank = GATE_PREFERENCE.index(button) if button in GATE_PREFERENCE else len(GATE_PREFERENCE)
            if share >= 0.9 and (best is None or (rank, -share) < (best[0], -best[1])):
                best = (rank, share, {"controller": hand, "button": button})
    return best[2] if best else None


def analyze(take: dict) -> dict:
    wins = windows()
    result = {"ok": False, "problems": [], "hands": {}, "measured": {}}
    hands = {}
    for hand in ("right", "left"):
        series = _series(take, hand)
        r = _analyze_hand(series, wins) if series else None
        if r: hands[hand] = r
    if not hands:
        result["problems"].append("no Joy-Con motion data in the recording"); return result
    primary = "right" if "right" in hands else "left"
    used = [primary]
    other = "left" if primary == "right" else "right"
    # The off hand joins whenever it turned in step with the primary: separate Joy-Cons wobble independently, so
    # its own axis fit can be loose; it gets a scale so its angles match the primary's before they're averaged.
    if other in hands and not any(p.startswith("barely") for p in hands[other]["problems"]):
        corr = _correlation(hands[primary], hands[other])
        result["measured"]["hands_correlation"] = None if corr is None else round(corr, 2)
        if corr is not None and corr > 0.8: used.append(other)
    result["problems"] = [f"{primary} hand: {p}" for p in hands[primary]["problems"]]
    span = lambda h: (hands[h]["right_lock_deg"] - hands[h]["left_lock_deg"]) / 2  # mean of both sides' furthest turn
    for hand in used:
        r = hands[hand]
        result["hands"][hand] = {"axis": r["axis"], "level": r["level"], "bias": r["bias"]}
        if hand != primary and span(hand) > 1: result["hands"][hand]["scale"] = round(span(primary) / span(hand), 3)
        result["measured"][hand] = {k: r[k] for k in ("right_lock_deg", "left_lock_deg", "on_axis")}
    # Your comfortable lock is full steering; slightly inside it so full lock is reachable without straining.
    result["full_lock_deg"] = round(max(15.0, 0.9 * span(primary)), 1)
    gate = detect_gate(take)
    if gate: result["gate"] = gate
    else: result["problems"].append("no button was held the whole time: hold your wheel button throughout")
    result["ok"] = not result["problems"]
    return result


def apply(source: dict, result: dict, take_name: str = "") -> None:
    source["hands"] = result["hands"]
    source["full_lock_deg"] = result["full_lock_deg"]
    if result.get("gate"): source["gate"] = result["gate"]
    source["wheel_calibration"] = {"take": take_name, "measured": result.get("measured", {})}


def summary(result: dict) -> str:
    gate = result.get("gate", {})
    both = "both hands" if len(result["hands"]) > 1 else f"{next(iter(result['hands']))} hand only"
    return (f"Wheel calibrated ✓  full lock = {result['full_lock_deg']:.0f}°, {both}, hold "
            f"{gate.get('controller', '?')} {gate.get('button', '?').upper()} to steer. Save the profile to keep it.")
