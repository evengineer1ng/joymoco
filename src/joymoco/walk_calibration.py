"""Guided walk setup: learn your pocket Joy-Cons' standing, normal-walk and fast-walk levels for an imu_walk mapping.

Take Lab's "Guided walk setup" prompts on screen and rumbles every Joy-Con (pockets included) at each step, so you
can follow it while walking around the room. Hold your walk button the whole time; the setup finds it. Per leg it
measures the resting gyro bias and which way a right turn reads, then replays the take through the same walk
runtime the engine uses to measure your swing envelope standing still (-> floor), walking normally and walking fast
(-> full stick at pace 100%), and how far the quarter turn registered.

Pure Python, no Tk.
"""
from __future__ import annotations

from statistics import median

from .imu_walk import LEGS, LegTrack, pace_value, update_leg
from .model import Hand, SensorSample, Vector3

STEPS = (
    ("get", "Joy-Cons in your front pockets. Face the screen and press and HOLD your walk button "
            "(keep holding it until the end)", 6.0),
    ("still", "Stand still", 3.0),
    ("walk", "WALK at your normal pace: around the room or on the spot (rumble = stop)", 10.0),
    ("still", "Stop. Stand still", 3.0),
    ("brisk", "Walk FAST: the pace that should max out the stick (rumble = stop)", 8.0),
    ("still", "Stop. Stand facing the screen", 5.0),
    ("turn", "Turn a QUARTER turn to your RIGHT on the spot ↻ (90°), then stand still", 4.0),
    ("still", "Stand still", 2.5),
)
TOTAL_S = sum(step[2] for step in STEPS)
NAME, TITLE, MAPPING_TYPE = "walk", "Guided walk setup (quick)", None  # None: creates/updates the imu_walk mapping itself
CONTROLLERS = ("right", "left", "left_leg", "right_leg")
GATE_PREFERENCE = ("zl", "zr", "sl", "sr", "capture", "minus", "home", "plus")


def pulse(key: str) -> tuple[float, int]:
    """Big buzz to start moving, a softer one to stop: you can follow it without looking at the screen."""
    return (.6, 140) if key in {"walk", "brisk", "turn"} else (.3, 60)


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


def _readings(take: dict, leg: str) -> list[tuple[float, list, list]] | None:
    """(t_ms, gyro, accel) per gyro reading, each with the latest accelerometer reading at or before it."""
    imu = take.get("imu", {}).get(leg, {})
    g, a = imu.get("gyro_dps"), imu.get("accel_g")
    if not g or not a or len(g.get("x", [])) < 50 or not a.get("x"): return None
    origin = (take.get("markers_ms") or {}).get("start") or 0.0
    out, j = [], 0
    for i, t in enumerate(g["t_ms"]):
        while j + 1 < len(a["t_ms"]) and a["t_ms"][j + 1] <= t: j += 1
        out.append((t - origin, [g["x"][i], g["y"][i], g["z"][i]], [a["x"][j], a["y"][j], a["z"][j]]))
    return out


def _in(t, start, end, trim_ms=0.0): return start + trim_ms <= t < end


def _replay(readings, config, source, wins) -> dict:
    """Run a leg through the walk runtime. Envelope per reading; heading integrated from the turn's start."""
    track, env, heading = LegTrack(), [], {}
    turn = next(((s, e) for k, s, e in wins if k == "turn"), None)
    after = next(((s, e) for (k, s, e), (k0, _, _) in zip(wins[1:], wins) if k0 == "turn"), None)
    for t, gyro, accel in readings:
        engaged = bool(turn and turn[0] <= t)
        if turn and engaged and "start" not in heading: track.heading = 0.0; heading["start"] = True
        update_leg(SensorSample(hand=Hand.LEFT_LEG, timestamp_ns=int(t * 1e6) + 1, gyro_dps=Vector3(*gyro),
                                acceleration_g=Vector3(*accel)), config, track, source, engaged)
        env.append((t, track.envelope))
        if after and _in(t, after[0] + 800, after[1]): heading.setdefault("vals", []).append(track.heading)
    return {"env": env, "turn_deg": median(heading["vals"]) if heading.get("vals") else None}


def _level(env, wins, key, trim_ms, pick=median):
    vals = [v for t, v in env for k, s, e in wins if k == key and _in(t, s, e, trim_ms)]
    return pick(vals) if vals else None


def _p90(vals): return sorted(vals)[int(0.9 * (len(vals) - 1))]


def _analyze_leg(readings, wins) -> dict | None:
    still = [g for t, g, _ in readings for k, s, e in wins if k == "still" and _in(t, s, e, 800)]
    if len(still) < 20: return None
    bias = [median(v[c] for v in still) for c in range(3)]
    config = {"bias": bias, "sign": 1.0}
    run = _replay(readings, config, {}, wins)
    turned = run["turn_deg"]
    return {"bias": [round(c, 3) for c in bias], "sign": -1.0 if (turned or 0) < 0 else 1.0,
            "turn_deg": None if turned is None else round(abs(turned), 1),
            "floor": _level(run["env"], wins, "still", 1200, _p90), "walk": _level(run["env"], wins, "walk", 1500),
            "brisk": _level(run["env"], wins, "brisk", 1500)}


def detect_gate(take: dict) -> dict | None:
    """The button held through (almost) the whole session after the get-ready step, on any Joy-Con."""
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


def analyze(take: dict, profile: dict | None = None) -> dict:
    wins = windows()
    result = {"ok": False, "problems": [], "notes": [], "legs": {}, "measured": {}}
    legs = {}
    for leg in LEGS:
        readings = _readings(take, leg)
        r = _analyze_leg(readings, wins) if readings else None
        if r: legs[leg] = r
        else: result["notes"].append(f"no motion from the {leg.replace('_', ' ')} Joy-Con")
    if not legs:
        result["problems"].append("no pocket Joy-Con motion in the recording (are both legs assigned in Devices?)")
        return result
    for leg, r in legs.items():
        result["measured"][leg] = {k: (round(r[k], 1) if isinstance(r[k], float) else r[k])
                                   for k in ("floor", "walk", "brisk", "turn_deg")}
    floor = max(r["floor"] for r in legs.values() if r["floor"] is not None)
    walk = median([r["walk"] for r in legs.values() if r["walk"] is not None])
    brisk = median([r["brisk"] for r in legs.values() if r["brisk"] is not None])
    floor_dps = max(8.0, 1.3 * floor)
    if walk < 2 * floor_dps: result["problems"].append(
        f"walking barely registered ({walk:.0f} °/s vs {floor_dps:.0f} standing): walk with a real stride")
    brisk_dps = max(brisk, walk * 1.15)
    if brisk < walk * 1.1: result["notes"].append("your fast walk wasn't much faster than normal, so normal walking "
                                                  "nearly maxes the stick (lower Pace if that's too much)")
    turns = [r["turn_deg"] for r in legs.values() if r["turn_deg"] is not None]
    turn = median(turns) if turns else 0.0
    if not 45 <= turn <= 150: result["problems"].append(
        f"the quarter turn registered as {turn:.0f}°: turn about 90° right on the spot")
    for leg, r in legs.items():
        result["legs"][leg] = {"bias": r["bias"], "sign": r["sign"]}
    result["floor_dps"], result["brisk_dps"] = round(floor_dps, 1), round(brisk_dps, 1)
    result["measured"].update(turn_deg=round(turn, 1), walk_dps=round(walk, 1), brisk_dps=round(brisk, 1))
    result["walk_push"] = round(pace_value(walk, {"floor_dps": floor_dps, "brisk_dps": brisk_dps}), 2)
    gate = detect_gate(take)
    if gate: result["gate"] = gate
    else: result["problems"].append("no button was held the whole time: hold your walk button throughout")
    result["ok"] = not result["problems"]
    return result


def apply(source: dict, result: dict, take_name: str = "") -> None:
    source["legs"] = result["legs"]
    source["floor_dps"], source["brisk_dps"] = result["floor_dps"], result["brisk_dps"]
    source.setdefault("pace", 1.0)
    if result.get("gate"): source["gate"] = result["gate"]
    source["walk_calibration"] = {"take": take_name, "measured": result.get("measured", {})}


def apply_profile(profile: dict, result: dict, take_name: str = "") -> list[str]:
    """Update the profile's imu_walk mapping (created on first setup). Returns notes for the user."""
    mappings = profile.setdefault("mappings", [])
    mapping = next((m for m in mappings if m.get("source", {}).get("type") == "imu_walk"), None)
    if mapping is None:
        mapping = {"id": "walk", "enabled": True, "layer": "default",
                   "comment": "Walk mode: hold the walk button; pocket Joy-Cons walk you around (direction = the way "
                              "you've turned since pressing, push = pace). Adds to the plain left stick.",
                   "source": {"type": "imu_walk"}, "output": {"control": "left_stick"}}
        mappings.append(mapping)
    apply(mapping["source"], result, take_name)
    return list(result.get("notes", []))


def summary(result: dict) -> str:
    gate = result.get("gate", {})
    legs = " + ".join(leg.replace("_leg", "") for leg in result["legs"])
    return (f"Walk mode set up ✓  hold {gate.get('controller', '?')} {gate.get('button', '?').upper()} and walk; "
            f"legs: {legs}; your normal walk = {result['walk_push']:.0%} stick, fast walk = full; "
            f"quarter turn read as {result['measured']['turn_deg']:.0f}°. Save the profile to keep it.")
