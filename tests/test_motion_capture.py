import math
import random

from joymoco import motion_capture as mc

REST = {"right": [0.0, 0.43, 0.0], "left": [0.0, 0.43, 0.0]}


def jab(t_ms, hand):
    """A jab burst: forward accel spike + a wrist roll, ~120 ms."""
    if not 0 <= t_ms < 120: return [0, 0, 0], [0, 0, 0]
    k = math.sin(math.pi * t_ms / 120)
    sign = 1 if hand == "right" else -1
    return [0, 0, sign * 260 * k], [0, 0, 1.4 * k]


def flick(t_ms, hand):
    if not 0 <= t_ms < 150: return [0, 0, 0], [0, 0, 0]
    k = math.sin(math.pi * t_ms / 150)
    return [320 * k, 0, 0], [0, 0.9 * k, 0]


def session_take(card, gate=("right", "y"), react_ms=250, seed=7, drop_rep=None, wild_normal=False):
    session = mc.MotionSession(card)
    rng = random.Random(seed)
    polled = {h: {"t_ms": [], "buttons": [], "stick": [], "triggers": [], "gyro_dps": [], "accel_g": []} for h in ("left", "right")}
    wins = session.windows()
    rep_index = {}
    t = 0.0
    while t < session.TOTAL_S * 1000:
        key, start, end = next(w for w in wins if w[1] <= t < w[2]) if t < wins[-1][2] else wins[-1]
        for hand in ("left", "right"):
            g = [rng.gauss(0, 4) for _ in range(3)]
            a = [REST[hand][c] + rng.gauss(0, .01) for c in range(3)]
            if key == "normal":  # looking around, shifting grip: slow, big-ish
                amp = 160 if wild_normal else 70
                g = [g[0] + amp * math.sin(t / 300 + (hand == "left")), g[1] + 50 * math.sin(t / 450), g[2] + 40 * math.cos(t / 380)]
                a = [a[0] + .15 * math.sin(t / 500), a[1], a[2] + .2 * math.sin(t / 350)]
            if key.startswith("go:"):
                variant = key[3:]
                n = rep_index.setdefault((variant, start), len([k for k in rep_index if k[0] == variant]))
                v = next(v for v in card.variants if v.name == variant)
                if hand in v.hands and n != drop_rep:
                    dg, da = (flick if "flick" in variant else jab)(t - start - react_ms, hand)
                    g = [g[c] + dg[c] for c in range(3)]; a = [a[c] + da[c] for c in range(3)]
                elif hand not in v.hands:  # the other hand twitches a bit
                    g = [g[c] + (25 if c == 2 else 0) * math.sin(max(0, t - start - react_ms) / 40) for c in range(3)]
            held = [gate[1]] if gate and hand == gate[0] and t > 1500 else []
            p = polled[hand]
            p["t_ms"].append(t); p["buttons"].append(held); p["stick"].append([0, 0]); p["triggers"].append([0, 0])
            p["gyro_dps"].append(g); p["accel_g"].append(a)
        t += 7.5
    return session, {"polled": polled, "markers_ms": {"start": 0.0}}


PROFILE = {"filtering": {"alpha": 0.42}, "calibration": {}, "mappings": [
    {"id": "right-y-x", "enabled": True, "source": {"type": "button", "controller": "right", "button": "y"}, "output": {"button": "x"}}],
    "gestures": [], "macros": []}


def test_melee_session_trains_two_variants_and_proves_them_by_replay():
    session, take = session_take(mc.CARDS[0])
    result = session.analyze(take, PROFILE)
    assert result["ok"], result["problems"]
    assert result["gate"] == {"controller": "right", "button": "y"}
    assert [v["hits"] for v in result["variants"]] == [5, 5] and result["false_fires"] == 0
    profile = {**PROFILE, "mappings": [dict(m) for m in PROFILE["mappings"]], "gestures": [], "macros": []}
    notes = session.apply_profile(profile, result, "t.json")
    assert {g["variant_name"] for g in profile["gestures"]} == {"right jab", "left jab"}
    assert profile["mappings"][0]["enabled"] is False and notes  # Y is the gate now
    assert profile["macros"][0]["steps"][1]["delay_ms"] == mc.TAP_MS
    # re-training replaces, never piles up
    session.apply_profile(profile, result, "t2.json")
    assert len(profile["gestures"]) == 2


def test_jump_needs_both_hands_and_finds_a_rail_gate():
    session, take = session_take(mc.CARDS[1], gate=("left", "zr"))
    result = session.analyze(take, PROFILE)
    assert result["ok"], result["problems"]
    assert result["gate"] == {"controller": "left", "button": "zr"}
    conds = result["gestures"][0]["stages"][1]["conditions"]
    assert {c["controller"] for c in conds} == {"left", "right"}


def test_a_missed_rep_is_reported_not_hidden():
    session, take = session_take(mc.CARDS[0], drop_rep=2)
    result = session.analyze(take, PROFILE)
    assert not result["ok"] and any("barely moved" in p or "reps fired" in p for p in result["problems"])


def test_no_held_gate_is_reported():
    session, take = session_take(mc.CARDS[0], gate=None)
    result = session.analyze(take, PROFILE)
    assert not result["ok"] and any("hold" in p for p in result["problems"])
