"""Guided motion capture: train a gated motion (e.g. hold Y + jab = Xbox X) from cued repetitions, not one take.

Take Lab runs a MotionSession like the other guided calibrations: big prompts, a strong rumble = "do it now",
nothing to click. You hold the gate button for the whole session (it's detected, whatever its name). The session
records several cued reps of each variant plus "normal movement" stretches where you hold the gate but don't do
the motion. Analysis then picks, per hand, the one sensor axis that best separates your reps from everything else,
puts the threshold in the gap with margin, and *replays the whole session through the real engine* to prove it:
every rep must fire exactly one tap, and the normal-movement stretches must fire none. Only then is it accepted.

What the engine sees is what's measured: polled samples go through the profile's IMU calibration and filter first.
Pure Python, no Tk.
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass

from .diagnostics import DiagnosticsService
from .engine import MappingEngine
from .model import Hand, SensorSample, Vector3
from .output import NullVirtualGamepad

FIELDS = ("gyro_dps", "acceleration_g")
TAP_MS = 80            # explicit short tap: never long enough to become a game's "hold" action
COOLDOWN_MS = 350
GO_GRACE_MS = 400      # reaction time spill after the GO step ends
READY_TRIM_MS = 500    # the start of a READY step can still hold the previous rep's follow-through
FLOOR = {"gyro_dps": 90.0, "acceleration_g": None}  # accel floor is relative to the hand's resting |a|
TAP_BUTTONS = {"a", "b", "x", "y", "lb", "rb", "ls", "rs", "back", "start", "dpad_up", "dpad_down", "dpad_left", "dpad_right"}


@dataclass(frozen=True)
class Variant:
    name: str
    hands: tuple[str, ...]
    cue: str        # what to do on GO, short and loud


@dataclass(frozen=True)
class MotionCard:
    name: str
    target: str     # Xbox button the motion taps
    title: str
    gate_hint: str  # how the prompt names the gate button
    variants: tuple[Variant, ...]
    reps: int = 5


CARDS = (
    MotionCard("melee", "x", "Melee (Xbox X)", "Y", (
        Variant("right jab", ("right",), "JAB with your RIGHT hand!"),
        Variant("left jab", ("left",), "JAB with your LEFT hand!"))),
    MotionCard("jump", "a", "Jump (Xbox A)", "your JUMP button", (
        Variant("both hands flick up", ("left", "right"), "FLICK both hands UP!"),), reps=6),
)


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


class MotionSession:
    """One card as a guided session: the same interface Take Lab uses for aim/wheel calibration."""
    MAPPING_TYPE = None
    CONTROLLERS = ("left", "right")

    def __init__(self, card: MotionCard) -> None:
        self.card = card
        self.NAME = f"motion-{card.name}"
        self.TITLE = f"{card.title}"
        gate = card.gate_hint
        steps = [("get", f"Press and HOLD {gate} (keep holding it to the very end). Hands in your normal play position", 5.0),
                 ("rest", f"Keep holding {gate}. Hands relaxed and still", 2.0)]
        for v in card.variants:
            for rep in range(card.reps):
                steps.append((f"ready:{v.name}", f"Get ready: {v.name.upper()}  ({rep + 1}/{card.reps})", 1.6))
                steps.append((f"go:{v.name}", v.cue, 1.2))
        steps += [("normal", f"Keep holding {gate} and move like normal play WITHOUT doing it: look around, "
                             f"shift your grip, steer the stick, nod, adjust", 7.0),
                  ("rest", "Relax, hands still", 2.0)]
        self.STEPS = tuple(steps)
        self.TOTAL_S = sum(s[2] for s in steps)

    def step_at(self, elapsed_s: float):
        t = 0.0
        for index, (key, text, seconds) in enumerate(self.STEPS):
            if elapsed_s < t + seconds: return index, key, text, t + seconds - elapsed_s
            t += seconds
        return -1, "done", "Done.", 0.0

    def pulse(self, key: str):
        """(strength, ms) rumble at a step change: GO is the loud cue, the rest are soft."""
        return (0.9, 140) if key.startswith("go:") else (0.2, 50)

    def windows(self):
        out, t = [], 0.0
        for key, _, seconds in self.STEPS:
            out.append((key, t * 1000, (t + seconds) * 1000)); t += seconds
        return out

    def analyze(self, take: dict, profile: dict) -> dict:
        return analyze(self, take, profile)

    def apply_profile(self, profile: dict, result: dict, take_name: str = "") -> list[str]:
        return apply(self, profile, result, take_name)

    def summary(self, result: dict) -> str:
        gate = result["gate"]
        parts = [f"{v['name']} {v['hits']}/{v['reps']}" for v in result["variants"]]
        return (f"{self.card.title} trained ✓  hold {gate['controller']} {gate['button'].upper()} + motion. "
                f"{', '.join(parts)}, {result['false_fires']} false fires in normal movement. Save the profile to keep it.")


# ---- analysis ----------------------------------------------------------------------------------------------

def _samples(take: dict, profile: dict) -> list[SensorSample]:
    """Every polled sample of the take as the engine received it, in time order."""
    origin = (take.get("markers_ms") or {}).get("start") or 0.0
    out = []
    for hand, poll in (take.get("polled") or {}).items():
        try: h = Hand(hand)
        except ValueError: continue
        for i, t in enumerate(poll.get("t_ms", [])):
            g = poll["gyro_dps"][i]; a = poll["accel_g"][i]
            stick = (poll.get("stick") or [[0, 0]] * (i + 1))[i]; trig = (poll.get("triggers") or [[0, 0]] * (i + 1))[i]
            out.append((t - origin, SensorSample(hand=h, timestamp_ns=int((t - origin) * 1e6) + 1_000_000_000,
                buttons=frozenset(poll["buttons"][i]), stick2_x=stick[0], stick2_y=stick[1],
                trigger_left=trig[0], trigger_right=trig[1], gyro_dps=Vector3(*g), acceleration_g=Vector3(*a))))
    out.sort(key=lambda item: item[0])
    return [s for _, s in out]


def _processed(samples: list[SensorSample], profile: dict) -> dict[str, list[tuple[float, SensorSample]]]:
    """Per hand: (t_ms, sample) exactly as gesture detectors see it (profile IMU calibration + filter)."""
    engine = MappingEngine(_bare_profile(profile, [], []), NullVirtualGamepad(), DiagnosticsService())
    series: dict[str, list] = {}
    for s in samples:
        out = engine.filters.apply(engine.calibration.apply(s))
        series.setdefault(s.hand.value, []).append(((s.timestamp_ns - 1_000_000_000) / 1e6, out))
    return series


def _bare_profile(profile: dict, gestures: list, macros: list) -> dict:
    return {"filtering": copy.deepcopy(profile.get("filtering", {})), "calibration": copy.deepcopy(profile.get("calibration", {})),
            "mappings": [], "gestures": gestures, "macros": macros}


def detect_gate(samples: list[SensorSample], session: MotionSession) -> dict | None:
    get_ms = session.STEPS[0][2] * 1000
    end_ms = session.TOTAL_S * 1000 - 1500
    best = None
    for hand in {s.hand for s in samples}:
        rows = [s.buttons for s in samples if s.hand == hand and get_ms <= (s.timestamp_ns - 1e9) / 1e6 < end_ms]
        if len(rows) < 20: continue
        for button in set().union(*rows):
            share = sum(button in r for r in rows) / len(rows)
            if share >= 0.9 and (best is None or share > best[0]): best = (share, {"controller": hand.value, "button": button})
    return best[1] if best else None


def _value(sample: SensorSample, field: str, axis: str) -> float:
    return getattr(sample, field).axis(axis)


def _peak(series, start, end, field, axis, sign) -> float:
    vals = [sign * _value(s, field, axis) for t, s in series if start <= t < end]
    return max(vals) if vals else float("-inf")


def _rest_accel(series, wins) -> float:
    mags = [(_value(s, "acceleration_g", "x") ** 2 + _value(s, "acceleration_g", "y") ** 2 + _value(s, "acceleration_g", "z") ** 2) ** .5
            for k, a, b in wins if k == "rest" for t, s in series if a + 300 <= t < b]
    mags.sort()
    return mags[len(mags) // 2] if mags else 1.0


def _feature_for(series, wins, variant: Variant, rest_accel: float):
    """The single (field, axis, sign) on this hand that best separates this variant's reps from everything else."""
    reps = [(a, b + GO_GRACE_MS) for k, a, b in wins if k == f"go:{variant.name}"]
    negatives = []
    for k, a, b in wins:
        if k in {"normal", "rest"}: negatives.append((a, b))
        elif k.startswith("ready:"): negatives.append((a + READY_TRIM_MS, b))
        elif k.startswith("go:") and k != f"go:{variant.name}": negatives.append((a, b + GO_GRACE_MS))  # other variants
    best = None
    for field in FIELDS:
        floor = FLOOR[field] if FLOOR[field] is not None else 1.6 * rest_accel
        for axis in "xyz":
            for sign in (1, -1):
                pos = [_peak(series, a, b, field, axis, sign) for a, b in reps]
                neg = max(_peak(series, a, b, field, axis, sign) for a, b in negatives)
                low = min(pos)
                if low <= floor: continue
                neg_ref = max(neg, 0.5 * floor)
                ratio = low / neg_ref
                if best is None or ratio > best["ratio"]:
                    threshold = max(floor, neg_ref + 0.35 * (low - neg_ref))
                    best = {"field": field, "axis": axis, "sign": sign, "ratio": round(ratio, 2),
                            "threshold": round(sign * threshold, 3 if field == "acceleration_g" else 1),
                            "reps_min": round(low, 2), "reps": [round(p, 2) for p in pos], "normal_max": round(neg, 2)}
    return best


def gesture_for(session: MotionSession, variant: Variant, gate: dict, features: dict) -> dict:
    conditions = []
    for hand, f in features.items():
        cond = {"controller": hand, "field": f["field"], "axis": f["axis"]}
        cond["min" if f["sign"] > 0 else "max"] = f["threshold"]
        conditions.append(cond)
    target = session.card.target
    return {"id": f"motion-{target}-{slug(variant.name)}", "type": "staged", "enabled": True, "cooldown_ms": COOLDOWN_MS,
            "macro": f"motion-{target}-tap", "xbox_target": target, "variant_name": variant.name, "capture_motion": True,
            "guided_motion": session.card.name,
            "stages": [{"name": f"press {gate['button']}", "conditions": [{"controller": gate["controller"], "button_pressed": gate["button"]}]},
                       {"name": variant.name, "conditions": conditions}]}


def tap_macro(target: str) -> dict:
    return {"id": f"motion-{target}-tap", "steps": [{"type": "button_press", "button": target},
                                                     {"type": "button_release", "button": target, "delay_ms": TAP_MS}]}


def replay(samples: list[SensorSample], profile: dict, gestures: list[dict], target: str) -> list[float]:
    """Run the session through the real engine with only these gestures; times (ms) the target button went down."""
    engine = MappingEngine(_bare_profile(profile, copy.deepcopy(gestures), [tap_macro(target)]), NullVirtualGamepad(), DiagnosticsService())
    presses, down = [], False
    for s in samples:
        engine.process(s)
        now = target in engine.state.buttons
        if now and not down: presses.append((s.timestamp_ns - 1e9) / 1e6)
        down = now
    return presses


def analyze(session: MotionSession, take: dict, profile: dict) -> dict:
    result = {"ok": False, "problems": [], "variants": [], "gestures": [], "false_fires": 0}
    samples = _samples(take, profile)
    if not samples:
        result["problems"].append("no controller data in the recording"); return result
    gate = detect_gate(samples, session)
    if not gate:
        result["problems"].append(f"no button was held the whole time: hold {session.card.gate_hint} throughout"); return result
    result["gate"] = gate
    series = _processed(samples, profile)
    wins = session.windows()
    for variant in session.card.variants:
        features = {}
        for hand in variant.hands:
            if hand not in series:
                result["problems"].append(f"{variant.name}: no {hand} Joy-Con data"); continue
            f = _feature_for(series[hand], wins, variant, _rest_accel(series[hand], wins))
            if not f:
                result["problems"].append(f"{variant.name}: the {hand} hand barely moved on some reps"); continue
            if f["ratio"] < 1.3:
                result["problems"].append(f"{variant.name}: {hand} hand's motion looks too much like normal movement "
                                          f"(only {f['ratio']}× bigger): make it snappier")
            features[hand] = f
        if len(features) == len(variant.hands):
            result["gestures"].append(gesture_for(session, variant, gate, features))
        result["variants"].append({"name": variant.name, "features": features, "reps": session.card.reps, "hits": 0})
    if not result["gestures"]:
        return result
    # Proof: replay the session through the real engine.
    presses = replay(samples, profile, result["gestures"], session.card.target)
    claimed = set()
    for v in result["variants"]:
        hits = 0
        for k, a, b in wins:
            if k != f"go:{v['name']}": continue
            inside = [p for p in presses if a <= p < b + GO_GRACE_MS]
            claimed.update(inside)
            if len(inside) == 1: hits += 1
            elif len(inside) > 1: result["problems"].append(f"{v['name']}: one rep fired {len(inside)} times")
        v["hits"] = hits
        if hits < v["reps"]:
            result["problems"].append(f"{v['name']}: only {hits}/{v['reps']} reps fired in the replay")
    get_end = wins[0][2]
    stray = [p for p in presses if p not in claimed and p >= get_end]
    result["false_fires"] = len(stray)
    if stray: result["problems"].append(f"{len(stray)} false fire(s) outside the reps (at {', '.join(f'{p / 1000:.1f}s' for p in stray)})")
    result["presses_ms"] = [round(p) for p in presses]
    result["ok"] = not result["problems"]
    return result


def apply(session: MotionSession, profile: dict, result: dict, take_name: str = "") -> list[str]:
    """Write the gestures + tap macro, replacing this card's earlier guided gestures. Returns notes for the user."""
    target, notes = session.card.target, []
    gestures = profile.setdefault("gestures", [])
    gestures[:] = [g for g in gestures if g.get("guided_motion") != session.card.name]
    for g in result["gestures"]:
        g = copy.deepcopy(g); g["guided_take"] = take_name; gestures.append(g)
    macros = profile.setdefault("macros", [])
    macros[:] = [m for m in macros if m.get("id") != f"motion-{target}-tap"]; macros.append(tap_macro(target))
    # The gate is now the motion's arming button: a plain binding on it would press its Xbox button on every press.
    gate = result["gate"]
    for m in profile.get("mappings", []):
        src = m.get("source", {})
        if src.get("type") == "button" and src.get("controller") == gate["controller"] and src.get("button") == gate["button"] \
                and m.get("enabled", True):
            m["enabled"] = False
            notes.append(f"plain {gate['controller']} {gate['button'].upper()} → Xbox "
                         f"{(m.get('output', {}).get('button') or m.get('output', {}).get('control', '?')).upper()} switched off "
                         f"(it's the gate now; re-enable it in the Mapper if you want it back)")
    return notes
