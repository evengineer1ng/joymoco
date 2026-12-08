"""Walk straight test: how straight does walk mode keep you while you march in place facing one way?

Take Lab's "Walk straight test" has you hold your walk button facing the screen and march on the spot for 45 s
(with a short pause in the middle, like stopping at a crossing). The recording is then replayed through the same
walk runtime the engine uses, once per heading helper, so one march scores them all side by side:

- per pocket: drift rate (°/min) and per-step heading noise (how far the leg's heading jumps step to step);
- per helper: RMS and 95th-percentile error of the stick's direction from the way you latched, and its drift.

Nothing in your profile changes; the result is kept in the walk mapping (``walk_straight_test``) and the summary says
which helper(s) to switch on. Also runs from the command line on any take:
``python -m joymoco.walk_straight_test <take.json> [profile.json]``. Pure Python, no Tk.
"""
from __future__ import annotations

import json
import math
import sys
from statistics import pstdev

from . import walk_calibration
from .imu_walk import DEFAULTS, LEGS, walk_readings

STEPS = (
    ("get", "Joy-Cons in your pockets. FACE THE SCREEN, press and HOLD your walk button (keep holding to the end)", 6.0),
    ("still", "Stand still, facing the screen", 3.0),
    ("march", "MARCH IN PLACE facing the screen. Don't turn: we're measuring drift (rumble = pause)", 25.0),
    ("pause", "Pause: stand still, still facing the screen", 4.0),
    ("march", "MARCH IN PLACE again, same way (rumble = stop)", 20.0),
    ("still", "Stop. Stand still", 3.0),
)
TOTAL_S = sum(step[2] for step in STEPS)
NAME, TITLE, MAPPING_TYPE = "walk_test", "Walk straight test", None
CONTROLLERS = ("right", "left", "left_leg", "right_leg")
SETTLE_MS = 1500.0  # skip the first steps of each march: the stick is still ramping up

HELPERS = ("straight_deadband_deg", "straight_pull_dps", "stride_heading", "still_rezero_s", "direction")
OFF = {"straight_deadband_deg": 0.0, "straight_pull_dps": 0.0, "stride_heading": False, "still_rezero_s": 0.0,
       "direction": "legs"}
VARIANTS = (
    ("none", "No helpers", {}),
    ("deadband", "1 Straight band ±8° (+ pull back 2°/s)", {"straight_deadband_deg": 8.0, "straight_pull_dps": 2.0}),
    ("stride", "2 Once per stride", {"stride_heading": True}),
    ("rezero", "3 Re-zero when still 1 s", {"still_rezero_s": 1.0}),
    ("combo", "1 + 2 + 3", {"straight_deadband_deg": 8.0, "straight_pull_dps": 2.0, "stride_heading": True,
                            "still_rezero_s": 1.0}),
    ("hand", "4 Direction from right hand", {"direction": "hand"}),
    ("latched", "4 Throttle only (direction latched)", {"direction": "latched"}),
)


def pulse(key: str) -> tuple[float, int]:
    return (.6, 140) if key == "march" else (.3, 60)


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


def _walk_source(profile: dict | None) -> dict | None:
    mapping = next((m for m in (profile or {}).get("mappings", []) if m.get("source", {}).get("type") == "imu_walk"), None)
    return mapping["source"] if mapping else None


def _slope_per_min(points: list[tuple[float, float]]) -> float:
    if len(points) < 3: return 0.0
    mt = sum(t for t, _ in points) / len(points); mv = sum(v for _, v in points) / len(points)
    den = sum((t - mt) ** 2 for t, _ in points)
    return 0.0 if not den else sum((t - mt) * (v - mv) for t, v in points) / den * 60000.0


def _in_march(t: float, marches) -> bool:
    return any(s + SETTLE_MS <= t < e for s, e in marches)


def _score(rows, marches) -> dict | None:
    """Stick direction vs. the latched forward, over the marching (stick actually pushed) part."""
    pts = [(t, out) for t, out, _, pace, _, _ in rows if _in_march(t, marches) and pace > 0.05]
    if len(pts) < 20: return None
    errs = sorted(abs(v) for _, v in pts)
    return {"rms_deg": round(math.sqrt(sum(v * v for _, v in pts) / len(pts)), 1),
            "p95_deg": round(errs[int(0.95 * (len(errs) - 1))], 1),
            "drift_deg_min": round(_slope_per_min(pts), 1), "pushed_s": round(len(pts) / max(1, len(rows)) *
                                                                              (rows[-1][0] - rows[0][0]) / 1000, 1)}


def _per_leg(rows, marches) -> dict:
    """Each pocket on its own: drift, and per-step noise (heading at each of that leg's steps, step-to-step)."""
    out = {}
    for leg in rows[-1][4] if rows else {}:
        series = [(t, legs[leg]) for t, _, _, _, legs, _ in rows if leg in legs and _in_march(t, marches)]
        at_steps, last = [], None
        for t, _, _, _, legs, steps in rows:
            if leg in steps and steps[leg] != last:
                if last is not None and _in_march(t, marches): at_steps.append(legs[leg])
                last = steps[leg]
        jumps = [b - a for a, b in zip(at_steps, at_steps[1:])]
        march_s = sum(e - s - SETTLE_MS for s, e in marches) / 1000
        out[leg] = {"drift_deg_min": round(_slope_per_min(series), 1),
                    "step_noise_deg": round(pstdev(jumps), 2) if len(jumps) > 2 else None,
                    "steps": len(at_steps), "cadence_per_min": round(len(at_steps) / march_s * 60) if march_s > 0 else None,
                    "end_deg": round(series[-1][1], 1) if series else None}
    return out


def analyze(take: dict, profile: dict | None = None) -> dict:
    result = {"ok": False, "problems": [], "notes": [], "legs": {}, "variants": {}, "best": None}
    source = _walk_source(profile)
    if not source or not source.get("legs"):
        result["problems"].append("no walk mode in this profile yet: run Guided walk setup first"); return result
    readings = {leg: r for leg in LEGS if leg in source["legs"] for r in [walk_calibration._readings(take, leg)] if r}
    if not readings:
        result["problems"].append("no pocket Joy-Con motion in the recording (are both legs assigned in Devices?)")
        return result
    wins = windows()
    latch_ms = next(s for k, s, e in wins if k == "still")
    marches = [(s, e) for k, s, e in wins if k == "march"]
    end_ms = wins[-1][2]
    hand = walk_calibration._readings(take, str(source.get("heading_hand", DEFAULTS["heading_hand"])))
    configs = {leg: source["legs"][leg] for leg in readings}
    base = {k: v for k, v in source.items() if k not in HELPERS}
    current = {k: source[k] for k in HELPERS if k in source}
    variants = list(VARIANTS)
    if any(current.get(k, OFF[k]) != OFF[k] for k in HELPERS):
        variants.insert(1, ("current", "Your current settings", current))
    baseline = None
    for key, label, extra in variants:
        if extra.get("direction") == "hand" and not hand: continue
        rows = walk_readings(readings, configs, {**base, **OFF, **extra}, latch_ms, end_ms, hand_readings=hand)
        score = _score(rows, marches)
        if key == "none":
            baseline = rows
            result["legs"] = _per_leg(rows, marches)
        if score: result["variants"][key] = {"label": label, **score}
    if "none" not in result["variants"]:
        result["problems"].append("the stick hardly moved: march with a real knee lift the whole time"); return result
    steering = {k: v for k, v in result["variants"].items() if k not in {"latched", "current"}}
    best = min(steering, key=lambda k: steering[k]["rms_deg"])
    result["best"] = best
    noise = [v["step_noise_deg"] for v in result["legs"].values() if v["step_noise_deg"] is not None]
    if len(noise) == 2 and max(noise) > 2 * min(noise) + 1:
        worse = max(result["legs"], key=lambda leg: result["legs"][leg]["step_noise_deg"] or 0)
        result["notes"].append(f"the {worse.replace('_', ' ')} pocket is much noisier: a snugger pocket or turning "
                               "that Joy-Con to sit flat against the thigh may help")
    result["ok"] = True
    return result


def apply_profile(profile: dict, result: dict, take_name: str = "") -> list[str]:
    """Keep the scores with the walk mapping; switches nothing on (that's your call, per helper)."""
    source = _walk_source(profile)
    if source is not None:
        source["walk_straight_test"] = {"take": take_name, "legs": result.get("legs", {}),
                                        "variants": result.get("variants", {}), "best": result.get("best")}
    return list(result.get("notes", []))


def report(result: dict) -> str:
    lines = []
    for leg, v in result.get("legs", {}).items():
        lines.append(f"  {leg.replace('_', ' '):9}  drift {v['drift_deg_min']:+6.1f}°/min   per-step noise "
                     f"{v['step_noise_deg'] if v['step_noise_deg'] is not None else '?'}°   ({v['steps']} steps, "
                     f"ended at {v['end_deg']}°)")
    lines.append(f"  {'helper':38} {'RMS':>6} {'95%':>6} {'drift/min':>10}")
    for key, v in result.get("variants", {}).items():
        mark = "  ← best that still steers" if key == result.get("best") else ""
        lines.append(f"  {v['label']:38} {v['rms_deg']:5.1f}° {v['p95_deg']:5.1f}° {v['drift_deg_min']:+9.1f}°{mark}")
    return "\n".join(lines)


def summary(result: dict) -> str:
    best = result["variants"][result["best"]]
    none = result["variants"]["none"]
    return (f"Walk straight test ✓  without helpers you were off by {none['rms_deg']:.0f}° on average "
            f"(drifting {none['drift_deg_min']:+.0f}°/min); best: {best['label']} → {best['rms_deg']:.1f}°.\n"
            + report(result) + "\nTurn helpers on in the Walk bar (or the walk mapping); nothing was changed.")


def main(argv: list[str]) -> int:
    try: sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # ✓ / ° on a Windows console
    except (AttributeError, ValueError): pass
    if not argv:
        print(__doc__); return 2
    take = json.load(open(argv[0], encoding="utf-8"))
    profile = json.load(open(argv[1], encoding="utf-8")) if len(argv) > 1 else None
    if profile is None and take.get("walk_calibration", {}).get("legs"):
        cal = take["walk_calibration"]  # a walk-setup take carries its own calibration
        profile = {"mappings": [{"source": {"type": "imu_walk", "legs": cal["legs"], "floor_dps": cal["floor_dps"],
                                            "brisk_dps": cal["brisk_dps"], "gate": cal.get("gate")}}]}
    result = analyze(take, profile)
    if not result["ok"]: print("Problems:", "; ".join(result["problems"])); return 1
    print(summary(result))
    for note in result["notes"]: print("Note:", note)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
