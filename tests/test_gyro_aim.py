import math

from joymoco.diagnostics import DiagnosticsService
from joymoco.engine import MappingEngine
from joymoco.model import Hand, SensorSample, Vector3
from joymoco.output import NullVirtualGamepad


class Clock:
    def __init__(self): self.ns = 0
    def __call__(self): self.ns += 5_000_000; return self.ns


def make(mappings):
    profile = {"filtering": {"alpha": 1}, "gestures": [], "macros": [], "mappings": mappings}
    output = NullVirtualGamepad()
    return MappingEngine(profile, output, DiagnosticsService()), output


def aim_mapping(**overrides):
    source = {"type": "gyro_aim", "controller": "right", "yaw": "z", "pitch": "x",
              "stick": {"controller": "right", "stick": "right", "deadzone": 0.1},
              "gate": {"controller": "left", "button": "zl"},
              "sensitivity": 1.0, "full_stick_dps": 100.0, "anti_deadzone": 0.2,
              "tighten_dps": 0.0, "smooth_below_dps": 0.0, "auto_bias": False}
    source.update(overrides)
    return {"id": "aim", "enabled": True, "layer": "default", "source": source, "output": {"control": "right_stick"}}


def feed(engine, clock, *, aiming=False, gyro=Vector3(), stick=(0.0, 0.0), accel=Vector3(), right_buttons=()):
    engine.process(SensorSample(hand=Hand.LEFT, timestamp_ns=clock(), buttons=frozenset({"zl"} if aiming else ())))
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=clock(), gyro_dps=gyro, acceleration_g=accel,
        stick2_x=stick[0], stick2_y=stick[1], buttons=frozenset(right_buttons)))
    return engine.state.right_stick


def button(mapping_id, hand, source_button, target):
    return {"id": mapping_id, "enabled": True, "layer": "default",
            "source": {"type": "button", "controller": hand, "button": source_button}, "output": {"button": target}}


def test_two_bindings_of_one_button_are_ored_not_cancelled():
    engine, _ = make([button("a1", "right", "b", "a"), button("a2", "right", "sr", "a"), button("a3", "left", "b", "a")])
    clock = Clock()
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=clock(), buttons=frozenset({"b"})))
    assert "a" in engine.state.buttons  # the second same-hand binding (SR, not held) no longer releases it
    engine.process(SensorSample(hand=Hand.LEFT, timestamp_ns=clock()))
    assert "a" in engine.state.buttons  # another hand's sample arriving doesn't release it either
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=clock()))
    assert "a" not in engine.state.buttons
    engine.process(SensorSample(hand=Hand.LEFT, timestamp_ns=clock(), buttons=frozenset({"b"})))
    assert "a" in engine.state.buttons


def test_button_mapping_can_pull_a_trigger():
    engine, _ = make([{"id": "lt", "source": {"type": "button", "controller": "left", "button": "zl"},
                       "output": {"control": "left_trigger"}}])
    clock = Clock()
    engine.process(SensorSample(hand=Hand.LEFT, timestamp_ns=clock(), buttons=frozenset({"zl"})))
    assert engine.state.left_trigger == 1.0
    engine.process(SensorSample(hand=Hand.LEFT, timestamp_ns=clock()))
    assert engine.state.left_trigger == 0.0


def test_slow_gyro_clears_the_games_dead_zone_while_aiming():
    engine, _ = make([aim_mapping()])
    clock = Clock()
    x, y = feed(engine, clock, aiming=True, gyro=Vector3(0, 0, 10))  # 10 °/s of a 100 °/s full stick
    assert math.isclose(x, 0.2 + 0.8 * 0.1) and y == 0.0
    x, _ = feed(engine, clock, aiming=True, gyro=Vector3(0, 0, 1))
    assert x > 0.2  # even 1 °/s turns the camera: it lands just past the anti-deadzone, never inside it


def test_gyro_is_ignored_unless_aiming_and_never_latches():
    engine, _ = make([aim_mapping()])
    clock = Clock()
    assert feed(engine, clock, gyro=Vector3(0, 0, 50)) == (0.0, 0.0)
    assert feed(engine, clock, aiming=True, gyro=Vector3(0, 0, 50))[0] > 0.5
    assert feed(engine, clock, gyro=Vector3(0, 0, 50)) == (0.0, 0.0)  # release ZL: gyro gone the same tick


def test_stick_aims_on_its_own_and_adds_to_gyro():
    engine, _ = make([aim_mapping()])
    clock = Clock()
    stick_only = feed(engine, clock, stick=(0.55, 0.0))  # 0.5 of travel past the 0.1 physical dead zone
    assert math.isclose(stick_only[0], 0.2 + 0.8 * 0.5)
    combined = feed(engine, clock, aiming=True, stick=(0.55, 0.0), gyro=Vector3(0, 0, 20))
    assert math.isclose(combined[0], 0.2 + 0.8 * 0.7)
    assert feed(engine, clock, stick=(0.05, 0.0)) == (0.0, 0.0)  # Joy-Con stick drift stays dead


def test_gyro_toggle_off_keeps_the_stick():
    engine, _ = make([aim_mapping(gyro_enabled=False)])
    clock = Clock()
    assert feed(engine, clock, aiming=True, gyro=Vector3(0, 0, 50)) == (0.0, 0.0)
    assert feed(engine, clock, aiming=True, stick=(1.0, 0.0))[0] == 1.0


def test_hold_toggle_flips_gyro_once_per_hold():
    mapping = aim_mapping(gyro_toggle={"controller": "right", "button": "home", "hold_ms": 50})
    engine, _ = make([mapping])
    clock = Clock()
    for _ in range(20): feed(engine, clock, right_buttons={"home"})
    assert mapping["source"]["gyro_enabled"] is False
    feed(engine, clock)
    for _ in range(20): feed(engine, clock, right_buttons={"home"})
    assert mapping["source"]["gyro_enabled"] is True


def test_tightening_suppresses_tremor_but_not_real_motion():
    engine, _ = make([aim_mapping(tighten_dps=3.0)])
    clock = Clock()
    tremor = feed(engine, clock, aiming=True, gyro=Vector3(0, 0, 0.5))[0] - 0.2
    real = feed(engine, clock, aiming=True, gyro=Vector3(0, 0, 10))[0] - 0.2
    assert tremor < 0.8 * 0.005 * 0.2  # 0.5 °/s scaled by 0.5/3
    assert math.isclose(real, 0.8 * 0.1)


def test_world_yaw_follows_gravity_not_the_grip():
    # Joy-Con held so its own x axis points up: turning the hand left/right spins it about x, not z.
    engine, _ = make([aim_mapping(yaw="world", pitch="z")])
    clock = Clock()
    for _ in range(5): feed(engine, clock, accel=Vector3(1, 0, 0))
    x, y = feed(engine, clock, aiming=True, accel=Vector3(1, 0, 0), gyro=Vector3(30, 0, 0))
    assert x > 0.4 and abs(y) < 1e-9


def test_a_gyro_reading_is_integrated_once_however_many_ticks_reuse_it():
    engine, _ = make([aim_mapping(smooth_below_dps=40.0)])
    clock = Clock()
    feed(engine, clock, aiming=True, gyro=Vector3(0, 0, 10))
    ema = engine.aim_states["aim"].ema
    engine.process(SensorSample(hand=Hand.LEFT, timestamp_ns=clock(), buttons=frozenset({"zl"})))
    engine.process(SensorSample(hand=Hand.LEFT, timestamp_ns=clock(), buttons=frozenset({"zl"})))
    assert engine.aim_states["aim"].ema == ema


def test_probe_overrides_the_right_stick_and_clears_on_reset():
    engine, output = make([aim_mapping()])
    clock = Clock()
    engine.aim_probe = (0.17, 0.0)
    feed(engine, clock, aiming=True, gyro=Vector3(0, 0, 50))
    assert output.last_state.right_stick == (0.17, 0.0)
    engine.emergency_reset("test")
    assert engine.aim_probe is None


def test_measured_pitch_vector_survives_a_canted_wrist():
    # Grip measured with pitch about local x. Cant the wrist 30° (gravity tilts in the y/z plane): pitching up
    # now spins partly about z too, but the projected vector still reads it as pure pitch, and yaw stays ~0.
    engine, _ = make([aim_mapping(yaw="world", pitch=[1.0, 0.0, 0.0])])
    clock = Clock()
    up = Vector3(0, math.cos(math.radians(30)), math.sin(math.radians(30)))
    for _ in range(5): feed(engine, clock, accel=up)
    x, y = feed(engine, clock, aiming=True, accel=up, gyro=Vector3(20, 0, 0))
    assert abs(x) < 1e-9 and math.isclose(y, 0.2 + 0.8 * 0.2)


def rifle(**overrides):
    return aim_mapping(yaw="z", pitch="x", hands={"right": {}, "left": {}}, **overrides)


def feed_both(engine, clock, right, left):
    engine.process(SensorSample(hand=Hand.LEFT, timestamp_ns=clock(), buttons=frozenset({"zl"}), gyro_dps=left))
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=clock(), gyro_dps=right))
    return engine.aim_states["aim"]


def test_rifle_grip_averages_hands_that_turn_together():
    engine, _ = make([rifle()])
    state = feed_both(engine, Clock(), Vector3(0, 0, 20), Vector3(0, 0, 24))
    assert state.two_handed and math.isclose(state.last_rates[0], 22)


def test_pistol_grip_ignores_a_free_off_hand():
    engine, _ = make([rifle()])
    state = feed_both(engine, Clock(), Vector3(0, 0, 20), Vector3(0, 0, -15))
    assert not state.two_handed and math.isclose(state.last_rates[0], 20)


def test_aim_stick_honours_its_orientation():
    engine, _ = make([aim_mapping(stick={"controller": "right", "stick": "right", "deadzone": 0.1, "rotation": "clockwise"})])
    x, y = feed(engine, Clock(), stick=(0.0, 0.55))   # pushed up, rotated right 90° -> aims right
    assert math.isclose(x, 0.2 + 0.8 * 0.5) and abs(y) < 1e-9


def test_mapper_right_stick_checkbox_edits_the_aim_instead_of_overriding_it():
    import json, tkinter as tk
    from pathlib import Path
    from joymoco.editor import XboxInputSurface
    profile = json.loads((Path(__file__).parent.parent / "profiles" / "gta6.json").read_text(encoding="utf-8"))
    root = tk.Tk(); root.withdraw()
    try:
        surface = XboxInputSurface(root, profile, lambda: None, lambda *a: None, lambda *a: None)
        aim = next(m for m in profile["mappings"] if m["source"].get("type") == "gyro_aim")
        assert surface.right_stick_passthrough.get() and surface.left_stick_passthrough.get()  # both show what's live
        surface.right_stick_passthrough.set(False); surface.set_right_stick_passthrough()
        assert "stick" not in aim["source"]                                        # gyro-only aiming
        surface.right_stick_passthrough.set(True); surface.set_right_stick_passthrough()
        assert aim["source"]["stick"]["controller"] == "right" and aim["source"]["stick"]["stick"] == "right"
        assert not any(m["id"] == "right-stick-passthrough" for m in profile["mappings"])  # never a 2nd, overriding mapping
        assert sum(m["source"].get("type") == "stick" and m["output"].get("control") == "left_stick" for m in profile["mappings"]) == 1
    finally:
        root.destroy()


class FakeMouse:
    def __init__(self): self.pos, self.moves, self.buttons = [500, 300], [], []
    def move(self, dx, dy): self.moves.append((dx, dy))
    def button(self, name, pressed): self.buttons.append((name, pressed))
    def position(self): return tuple(self.pos)
    def move_to(self, x, y): self.pos = [max(0, min(999, x)), max(0, min(599, y))]
    def screen_size(self): return (1000, 600)


def mouse_engine(output, **overrides):
    mouse = FakeMouse()
    profile = {"filtering": {"alpha": 1}, "gestures": [], "macros": [],
               "mappings": [aim_mapping(output=output, anti_deadzone=0.0, **overrides)]}
    return MappingEngine(profile, NullVirtualGamepad(), DiagnosticsService(), mouse_output=mouse), mouse


def test_desktop_mouse_lands_where_you_point():
    # 1000 px wide screen -> 500 px / 25° = 20 px per degree at sensitivity 1. Turn right 20° and up 5°.
    engine, mouse = mouse_engine("mouse_desktop")
    clock = Clock()
    for _ in range(101): feed(engine, clock, aiming=True, gyro=Vector3(0, 0, 20))   # right readings 10 ms apart: 1 s at 20 °/s
    for _ in range(25): feed(engine, clock, aiming=True, gyro=Vector3(20, 0, 0))  # 0.25 s at 20 °/s up
    assert abs(mouse.pos[0] - (500 + 400)) <= 25 and abs(mouse.pos[1] - (300 - 100)) <= 10
    assert engine.state.right_stick == (0.0, 0.0)  # the game pad's stick stays neutral while the mouse aims


def test_desktop_mouse_follows_a_real_mouse_move_and_stops_when_not_aiming():
    engine, mouse = mouse_engine("mouse_desktop")
    clock = Clock()
    for _ in range(20): feed(engine, clock, aiming=True, gyro=Vector3(0, 0, 20))
    mouse.pos = [100, 100]                                   # you moved the real mouse
    for _ in range(20): feed(engine, clock, aiming=True, gyro=Vector3(0, 0, 20))
    assert abs(mouse.pos[0] - (100 + 80)) <= 5 and mouse.pos[1] == 100  # 0.2 s at 20 °/s = 4° = 80 px
    before = tuple(mouse.pos)
    for _ in range(20): feed(engine, clock, aiming=False, gyro=Vector3(0, 0, 50))
    assert tuple(mouse.pos) == before


def test_game_mouse_sends_relative_moves_and_clicks():
    engine, mouse = mouse_engine("mouse_game")
    clock = Clock()
    for _ in range(101): feed(engine, clock, aiming=True, gyro=Vector3(0, 0, 20))
    assert abs(sum(dx for dx, _ in mouse.moves) - 400) <= 25
    feed(engine, clock, aiming=True, right_buttons={"zr"})
    feed(engine, clock, aiming=True)
    assert mouse.buttons == [("left", True), ("left", False)]


def test_switching_back_to_stick_releases_held_clicks():
    engine, mouse = mouse_engine("mouse_game")
    clock = Clock()
    feed(engine, clock, right_buttons={"zr"})
    engine.profile["mappings"][0]["source"]["output"] = "stick"
    feed(engine, clock, right_buttons={"zr"})
    assert mouse.buttons == [("left", True), ("left", False)]


def test_desktop_mouse_keeps_its_place_when_pointing_past_the_edge():
    engine, mouse = mouse_engine("mouse_desktop")
    clock = Clock()
    for _ in range(101): feed(engine, clock, aiming=True, gyro=Vector3(0, 0, 40))   # 40° right: 800 px, past the edge
    assert mouse.pos[0] == 999
    for _ in range(101): feed(engine, clock, aiming=True, gyro=Vector3(0, 0, -40))  # and back
    assert abs(mouse.pos[0] - 500) <= 10                                           # back at center, not shifted left


def test_up_down_has_its_own_dead_zone_and_speed():
    from joymoco.gyro_aim import GyroAimState, gyro_rate_fraction, to_game_stick
    source = {"anti_deadzone": 0.2, "anti_deadzone_pitch": 0.3, "full_stick_dps": 200.0, "full_stick_dps_pitch": 100.0,
              "sensitivity": 1.0, "vertical_scale": 1.0, "tighten_dps": 0.0, "smooth_below_dps": 0.0}
    assert abs(to_game_stick(0.001, 0.0, source)[0] - 0.2) < 1e-3       # sideways: the horizontal dead zone
    assert abs(to_game_stick(0.0, 0.001, source)[1] - 0.3) < 1e-3       # straight up: the vertical one
    x, y = to_game_stick(0.001, 0.001, source)
    assert abs(x - y) < 1e-9                                              # diagonals keep their direction
    yaw, pitch = gyro_rate_fraction(50.0, 50.0, source, GyroAimState())
    assert abs(yaw - 0.25) < 1e-9 and abs(pitch - 0.5) < 1e-9            # slower game pitch -> more stick up/down
    same = {"anti_deadzone": 0.2, "full_stick_dps": 200.0}
    assert abs(to_game_stick(0.0, 0.001, same)[1] - 0.2) < 1e-3          # unset = same as left/right


def test_dual_aim_lt_aims_the_game_stick_and_right_sl_drives_the_mouse():
    mouse = FakeMouse()
    stick_aim = aim_mapping(anti_deadzone=0.0)
    mouse_aim = aim_mapping(output="mouse_desktop", anti_deadzone=0.0, gate={"controller": "right", "button": "sl"})
    del mouse_aim["source"]["stick"]
    mouse_aim["id"] = "aim-mouse"
    profile = {"filtering": {"alpha": 1}, "gestures": [], "macros": [], "mappings": [stick_aim, mouse_aim]}
    engine = MappingEngine(profile, NullVirtualGamepad(), DiagnosticsService(), mouse_output=mouse)
    clock = Clock()
    x, _ = feed(engine, clock, aiming=True, gyro=Vector3(0, 0, 50), stick=(0.0, 0.0))  # ZL: the game's stick turns
    assert x > 0.4 and mouse.pos == [500, 300]                                         # ...and the cursor stays put
    for _ in range(10): x, _ = feed(engine, clock, aiming=False, gyro=Vector3(0, 0, 20), right_buttons={"sl"})
    assert x == 0.0 and mouse.pos[0] > 520                                             # SL: the cursor moves, not the game
    feed(engine, clock, right_buttons={"zr"})                                          # ZR without SL: a game shot only
    assert mouse.buttons == []
    feed(engine, clock, right_buttons={"zr", "sl"}); feed(engine, clock, right_buttons={"sl"})
    assert mouse.buttons == [("left", True), ("left", False)]
    x, _ = feed(engine, clock, stick=(0.9, 0.0))                                       # the plain right stick still aims
    assert x > 0.5
    mouse.pos = [100, 100]                                                             # your real mouse is left alone
    for _ in range(5): feed(engine, clock, gyro=Vector3(0, 0, 50))
    assert mouse.pos == [100, 100]
