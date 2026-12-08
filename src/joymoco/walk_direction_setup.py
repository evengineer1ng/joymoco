"""Guided walk setup: march & turn. Calibrates walk mode's *direction* against moments whose true direction is known.

The quick setup (walk_calibration) has you walk around freely, which is fine for pace but tells it nothing about which
way you were really facing. Here every step has a known answer: march in place facing the screen (0°), turn a quarter
right at rest (+90°), turn back (0°), then turn right *while marching* and keep marching that way (ends at +90°).

Per leg it learns, then checks against those answers:

- ``up`` / ``g_norm``: gravity standing still; ``lateral``: the axis your thigh swings about (the march's main
  rotation). Together they give the *thigh model*: "up" can only tilt about the swing axis, so a stride can't leak into
  the turn reading;
- ``leak``: what's left of your stride in the turn reading while marching straight (a least-squares fit; the vertical
  part of it is really gyro bias and goes into ``bias``);
- ``sign`` / ``gain``: so the quarter turns at rest read +90° and back to 0°;
- ``weight``: legs that stay straighter while marching count more.

The same take is also replayed with the classic model (the quick setup's), and the setup keeps whichever is closer
to the known answers, saying so. The pace levels (standing / marching / fast march) come from the same take.
Heading helpers are switched off (they were tuned against the classic model). Pure Python, no Tk.
"""
from __future__ import annotations

import math
from statistics import median

from . import walk_calibration
from .imu_walk import LEGS, LegTrack, _dot, _unit, update_leg
from .model import Hand, SensorSample, Vector3

STEPS = (
    ("get", "Joy-Cons in your front pockets. FACE THE SCREEN, press and HOLD your walk button (keep holding it to the "
            "end)", 6.0),
    ("still", "Stand still, facing the screen", 4.0),
    ("march", "MARCH IN PLACE facing the screen, your normal pace. Don't turn (rumble = stop)", 12.0),
    ("still", "Stop. Stand still, facing the screen", 3.0),
    ("brisk", "MARCH IN PLACE FAST, still facing the screen: the pace that should max the stick", 8.0),
    ("still", "Stop. Stand still, facing the screen", 3.0),
    ("turn_right", "Turn a QUARTER turn RIGHT on the spot ↻ (to face the right-hand wall), then stand still", 4.0),
    ("still_right", "Stand still, facing right", 3.0),
    ("turn_back", "Turn back LEFT ↺ to face the screen, then stand still", 4.0),
    ("still", "Stand still, facing the screen", 3.0),
    ("march_turn", "MARCH IN PLACE and slowly turn RIGHT while marching, until you face the right-hand wall", 10.0),
    ("march_right", "Keep MARCHING, facing the right-hand wall. Don't turn", 5.0),
    ("still_right", "Stop. Stand still, facing right", 3.0),
)
TOTAL_S = sum(step[2] for step in STEPS)
NAME, TITLE, MAPPING_TYPE = "walk_direction", "Guided walk setup: march & turn", None
CONTROLLERS = ("right", "left", "left_leg", "right_leg")
TRUTH = {"still": 0.0, "march": 0.0, "brisk": 0.0, "still_right": 90.0, "march_right": 90.0}  # ° right of the screen
SETTLE_MS = 1200.0  # skip each window's first moments (still settling / getting going)
HELPERS_OFF = {"straight_deadband_deg": 0.0, "straight_pull_dps": 0.0, "stride_heading": False,
               "still_rezero_s": 0.0, "direction": "legs"}


def pulse(key: str) -> tuple[float, int]:
    return (.6, 140) if key in {"march", "brisk", "turn_right", "turn_back", "march_turn"} else (.3, 60)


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


def _within(t, wins, keys, settle=SETTLE_MS):
    return any(k in keys and s + settle <= t < e for k, s, e in wins)


def _solve(a, b):
    """Gaussian elimination for a small dense system (None if singular)."""
    n = len(b); m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(m[r][c]))
        if abs(m[p][c]) < 1e-9: return None
        m[c], m[p] = m[p], m[c]
        for r in range(n):
            if r != c:
                f = m[r][c] / m[c][c]
                m[r] = [x - f * y for x, y in zip(m[r], m[c])]
    return [m[i][n] / m[i][i] for i in range(n)]


def _principal_axis(vectors) -> list | None:
    cov = [[sum(v[i] * v[j] for v in vectors) for j in range(3)] for i in range(3)]
    axis = [1.0, 0.0, 0.0]
    for seed in ([1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]):
        if any(abs(c) > 1e-9 for c in [sum(cov[i][j] * seed[j] for j in range(3)) for i in range(3)]):
            axis = seed; break
    for _ in range(60):
        axis = _unit([sum(cov[i][j] * axis[j] for j in range(3)) for i in range(3)]) or axis
    return axis


def _per_sample(readings, config, raw=False) -> list[tuple[float, list, float]]:
    """(t, bias-corrected gyro, turn rate) through the runtime, engaged throughout; raw: before sign/gain/leak."""
    track, out = LegTrack(), []
    base = {k: v for k, v in config.items() if k not in {"leak", "gain", "sign"}} if raw else config
    for t, gyro, accel in readings:
        update_leg(SensorSample(hand=Hand.LEFT_LEG, timestamp_ns=int(t * 1e6) + 1, gyro_dps=Vector3(*gyro),
                                acceleration_g=Vector3(*accel)), base, track, {}, True)
        w = [gyro[c] - track.bias[c] for c in range(3)]
        out.append((t, w, track.yaw_rate))
    return out


def _heading(rows, latch_ms):
    h, last, out = 0.0, None, []
    for t, _, rate in rows:
        if t < latch_ms: continue
        if last is not None: h += rate * max(0.0, min(0.05, (t - last) / 1000))
        last = t; out.append((t, h))
    return out


def _fit_sign_gain(heading, wins):
    """Least squares: gain·h ≈ truth over the windows where you stood still (direction known)."""
    pts = [(h, TRUTH[k]) for t, h in heading for k, s, e in wins if k in {"still", "still_right"} and s + 800 <= t < e]
    num = sum(h * y for h, y in pts); den = sum(h * h for h, _ in pts)
    if not den or not num: return 1.0, 1.0
    scale = num / den
    return (1.0 if scale > 0 else -1.0), abs(scale)


def _errors(series, wins) -> dict:
    """series: [(t, heading °)] -> error vs the known direction: straight march, turned-while-marching, at rest."""
    def rms(keys):
        vals = [h - TRUTH[k] for t, h in series for k, s, e in wins if k in keys and s + SETTLE_MS <= t < e]
        return math.sqrt(sum(v * v for v in vals) / len(vals)) if vals else None
    return {"straight": rms({"march", "brisk"}), "in_motion": rms({"march_right"}), "rest": rms({"still", "still_right"})}


def _total(err) -> float:
    return sum(v for v in (err["straight"], err["in_motion"], err["rest"]) if v is not None)


def _analyze_leg(readings, wins, latch_ms) -> dict | None:
    still = [(g, a) for t, g, a in readings if _within(t, wins, {"still"}, 800)]
    first = [(g, a) for t, g, a in readings if _within(t, wins, {"still"}, 800) and t < wins[1][2]]
    if len(still) < 20 or len(first) < 10: return None
    bias = [median(g[c] for g, _ in still) for c in range(3)]
    up = _unit([sum(a[c] for _, a in first) / len(first) for c in range(3)])
    if up is None: return None
    g_norm = sum(math.sqrt(_dot(a, a)) for _, a in first) / len(first)
    swing = []
    for t, g, a in readings:
        if _within(t, wins, {"march", "brisk"}):
            w = [g[c] - bias[c] for c in range(3)]
            swing.append([w[c] - _dot(w, up) * up[c] for c in range(3)])
    if len(swing) < 50: return None
    lateral = _principal_axis(swing)
    lateral = _unit([lateral[c] - _dot(lateral, up) * up[c] for c in range(3)])
    if lateral is None: return None
    thigh = {"bias": bias, "up": up, "lateral": lateral, "g_norm": g_norm}
    # Leak: while marching straight the true turn rate is 0, so rate ≈ leak·ω + b is all stride (and bias, b).
    rows = _per_sample(readings, thigh, raw=True)
    fit = [(w, r) for t, w, r in rows if _within(t, wins, {"march", "brisk"})]
    ata = [[0.0] * 4 for _ in range(4)]; atb = [0.0] * 4
    for w, r in fit:
        x = w + [1.0]
        for i in range(4):
            atb[i] += x[i] * r
            for j in range(4): ata[i][j] += x[i] * x[j]
    for i in range(3): ata[i][i] += 1.0 * len(fit) * 1e-3  # a touch of ridge: never chase noise
    sol = _solve(ata, atb)
    candidates = {}
    if sol:
        leak, b = sol[:3], sol[3]
        candidates["thigh+leak"] = {**thigh, "leak": [round(c, 5) for c in leak],
                                    "bias": [bias[c] + b * thigh["up"][c] for c in range(3)]}
    candidates["thigh"] = thigh
    candidates["classic"] = {"bias": bias}
    out = {}
    for name, config in candidates.items():
        heading = _heading(_per_sample(readings, {**config, "sign": 1.0}), latch_ms)
        sign, gain = _fit_sign_gain(heading, wins)
        config = {**config, "sign": sign, "gain": round(gain, 3)}
        series = [(t, h * sign * gain) for t, h in heading]
        raw_turn = [h * sign for t, h in heading if _within(t, wins, {"still_right"}, 800) and t < wins[8][1]]
        out[name] = {"config": config, "errors": _errors(series, wins), "series": series,
                     "turn_deg": round(median(raw_turn), 1) if raw_turn else None}
    return out


def _round(config):
    return {k: ([round(c, 4) for c in v] if isinstance(v, list) else round(v, 4) if isinstance(v, float) else v)
            for k, v in config.items()}


def analyze(take: dict, profile: dict | None = None) -> dict:
    wins = windows()
    latch_ms = wins[1][1]  # end of the first still: you're facing the screen, button held
    result = {"ok": False, "problems": [], "notes": [], "legs": {}, "measured": {}}
    legs = {}
    for leg in LEGS:
        readings = walk_calibration._readings(take, leg)
        if readings and max(max(abs(c) for c in g) for _, g, _ in readings) < 2.0:
            result["notes"].append(f"the {leg.replace('_', ' ')} Joy-Con sent no motion (disconnected?): set up "
                                   "with the other leg only; redo it once both are connected"); continue
        r = _analyze_leg(readings, wins, latch_ms) if readings else None
        if r:
            legs[leg] = (readings, r)
            shift = _pocket_shift(readings, wins)
            result["measured"].setdefault("pocket_shift_deg", {})[leg] = shift
            if shift > 8: result["notes"].append(
                f"the {leg.replace('_', ' ')} Joy-Con tilted {shift:.0f}° in your pocket during the setup: a snugger "
                "pocket (or a strap) makes direction much steadier")
        else: result["notes"].append(f"no usable motion from the {leg.replace('_', ' ')} Joy-Con")
    if not legs:
        result["problems"].append("no pocket Joy-Con motion in the recording (are both legs assigned in Devices?)")
        return result
    # Pick one model for both legs: the one whose *combined* heading is closest to the known directions.
    scores = {}
    for model in ("thigh", "classic"):  # (a fitted stride correction overfit on real marches: dropped)
        if not all(model in r for _, r in legs.values()): continue
        per = {leg: r[model] for leg, (_, r) in legs.items()}
        straight = {leg: max(0.5, p["errors"]["straight"] or 0.5) for leg, p in per.items()}
        weights = {leg: 1.0 / straight[leg] ** 2 for leg in per}
        total_w = sum(weights.values())
        weights = {leg: round(w / total_w * len(per), 3) for leg, w in weights.items()}
        combined = _combine_nearest(per, weights)
        err = _errors(combined, wins)
        scores[model] = {"errors": err, "total": _total(err), "weights": weights, "per": per}
    best = min(scores, key=lambda m: scores[m]["total"])
    chosen = scores[best]
    for leg, p in chosen["per"].items():
        result["legs"][leg] = {**_round(p["config"]), "weight": chosen["weights"][leg]}
        result["measured"][leg] = {"turn_deg": p["turn_deg"], **{k: _r(v) for k, v in p["errors"].items()}}
    result["model"] = best
    result["errors"] = {k: _r(v) for k, v in chosen["errors"].items()}
    result["compare"] = {m: {k: _r(v) for k, v in s["errors"].items()} for m, s in scores.items()}
    # Pace levels, through the chosen model.
    configs = {leg: result["legs"][leg] for leg in legs}
    env = {leg: _envelope(readings, configs[leg]) for leg, (readings, _) in legs.items()}
    # Standing level: each still step's typical level (a step where you were still settling can't dominate).
    floor = max(median([median(vals) for k, s, e in wins if k.startswith("still")
                        for vals in [[v for t, v in e_ if s + SETTLE_MS <= t < e]] if vals] or [0.0])
                for e_ in env.values())
    march = median([median([v for t, v in e if _within(t, wins, {"march"}, 1500)] or [0.0]) for e in env.values()])
    brisk = median([median([v for t, v in e if _within(t, wins, {"brisk"}, 1500)] or [0.0]) for e in env.values()])
    floor_dps = max(8.0, 1.5 * floor)
    if floor_dps > 0.5 * march:  # however you walk, your march is what walking means: never refuse it
        floor_dps = max(4.0, 0.5 * march)
        result["notes"].append("your standing and marching levels were close; set standing at half your march")
    result["floor_dps"], result["brisk_dps"] = round(floor_dps, 1), round(max(brisk, march * 1.15), 1)
    result["measured"].update(march_dps=round(march, 1), brisk_dps=round(brisk, 1))
    turns = [p["turn_deg"] for p in chosen["per"].values() if p["turn_deg"] is not None]
    if not turns or not any(45 <= t <= 150 for t in turns):
        result["problems"].append("the quarter turn at rest didn't register as roughly 90°: turn to face the "
                                  "right-hand wall, then stand still")
    err = result["errors"]
    if err["in_motion"] is not None and err["in_motion"] > 30:
        result["notes"].append(f"after turning mid-march, direction was {err['in_motion']:.0f}° off: a Joy-Con that "
                               "can shift or spin in a loose pocket is the usual cause (snug pocket or a strap helps)")
    gate = walk_calibration.detect_gate(take)
    if gate: result["gate"] = gate
    else: result["problems"].append("no button was held the whole time: hold your walk button throughout")
    result["ok"] = not result["problems"]
    return result


def _r(v): return None if v is None else round(v, 1)


def _pocket_shift(readings, wins) -> float:
    """How far the Joy-Con's own "down" moved between the still steps (it should only move if it moved in the pocket)."""
    ups = []
    for k, s, e in wins:
        if k.startswith("still"):
            acc = [a for t, _, a in readings if s + 800 <= t < e]
            if len(acc) > 5: ups.append(_unit([sum(a[c] for a in acc) / len(acc) for c in range(3)]))
    ups = [u for u in ups if u]
    if len(ups) < 2: return 0.0
    return round(max(math.degrees(math.acos(max(-1.0, min(1.0, _dot(u, ups[0]))))) for u in ups[1:]), 1)


def _p90(vals): return sorted(vals)[int(0.9 * (len(vals) - 1))]


def _envelope(readings, config):
    track, out = LegTrack(), []
    for t, gyro, accel in readings:
        update_leg(SensorSample(hand=Hand.LEFT_LEG, timestamp_ns=int(t * 1e6) + 1, gyro_dps=Vector3(*gyro),
                                acceleration_g=Vector3(*accel)), config, track, {}, False)
        out.append((t, track.envelope))
    return out


def _combine_nearest(per, weights):
    """Combined heading on the first leg's clock, each other leg at its latest reading (like the engine)."""
    legs = list(per)
    series = {leg: per[leg]["series"] for leg in legs}
    idx = {leg: 0 for leg in legs}
    out = []
    for t, _ in series[legs[0]]:
        total = acc = 0.0
        for leg in legs:
            s = series[leg]
            while idx[leg] + 1 < len(s) and s[idx[leg] + 1][0] <= t: idx[leg] += 1
            if s and s[idx[leg]][0] <= t + 20:
                acc += s[idx[leg]][1] * weights[leg]; total += weights[leg]
        if total: out.append((t, acc / total))
    return out


MODEL_NAMES = {"thigh+leak": "thigh model + stride correction", "thigh": "thigh model", "classic": "classic model"}


def apply(source: dict, result: dict, take_name: str = "") -> None:
    source["legs"] = result["legs"]
    source["floor_dps"], source["brisk_dps"] = result["floor_dps"], result["brisk_dps"]
    source.setdefault("pace", 1.0)
    source.update(HELPERS_OFF)
    if result.get("gate"): source["gate"] = result["gate"]
    source["walk_calibration"] = {"take": take_name, "setup": "march & turn", "model": result["model"],
                                  "measured": result.get("measured", {}), "errors": result.get("errors", {}),
                                  "compare": result.get("compare", {})}


def apply_profile(profile: dict, result: dict, take_name: str = "") -> list[str]:
    mappings = profile.setdefault("mappings", [])
    mapping = next((m for m in mappings if m.get("source", {}).get("type") == "imu_walk"), None)
    if mapping is None:
        walk_calibration.apply_profile(profile, {"legs": {}, "floor_dps": 15.0, "brisk_dps": 120.0}, take_name)
        mapping = next(m for m in mappings if m.get("source", {}).get("type") == "imu_walk")
    apply(mapping["source"], result, take_name)
    return list(result.get("notes", []))


def summary(result: dict) -> str:
    gate = result.get("gate", {}); e = result["errors"]
    lines = [f"Walk direction set up ✓  ({MODEL_NAMES[result['model']]})  hold {gate.get('controller', '?')} "
             f"{gate.get('button', '?').upper()} and walk. Off from the true direction by, on average:"]
    lines.append(f"  {'':34} {'straight march':>15} {'after turning mid-march':>24} {'standing':>9}")
    for model, err in result["compare"].items():
        mark = "  ← using" if model == result["model"] else ""
        cells = [f"{err[k]:.0f}°" if err[k] is not None else "?" for k in ("straight", "in_motion", "rest")]
        lines.append(f"  {MODEL_NAMES[model]:34} {cells[0]:>15} {cells[1]:>24} {cells[2]:>9}{mark}")
    lines.append("Keep straight helpers were switched off. Save the profile to keep it.")
    return "\n".join(lines)
