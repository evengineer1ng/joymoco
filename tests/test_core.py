from joymoco.gestures import GesturePhase, StagedGesture
from joymoco.macro import MacroRunner
from joymoco.model import Hand, SensorSample, Vector3, VirtualState
from joymoco.output import VGamepadXbox360
from joymoco.devices import SdlJoyConService
from joymoco.diagnostics import DiagnosticsService
from joymoco.engine import MappingEngine
from joymoco.output import NullVirtualGamepad
from joymoco.haptics import RumbleBridge
from joymoco.devices import JoyConDeviceService
from time import sleep
from joymoco.editor import MotionRecorderDialog, XboxInputSurface, validate_entry


def sample(hand, ns, orientation=0, gyro=0):
    return SensorSample(hand=hand, timestamp_ns=ns, orientation_deg=Vector3(orientation, 0, 0), gyro_dps=Vector3(gyro, 0, 0))


def test_generic_two_stage_combination():
    gesture = StagedGesture({"id": "combo", "type": "staged", "stages": [
        {"name": "armed", "conditions": [{"controller": "left", "field": "orientation_deg", "axis": "x", "min": 30}, {"controller": "right", "field": "orientation_deg", "axis": "x", "min": 30}]},
        {"name": "motion", "timeout_ms": 500, "conditions": [{"controller": "left", "field": "gyro_dps", "axis": "x", "max": -150}, {"controller": "right", "field": "gyro_dps", "axis": "x", "max": -150, "buttons_held": ["shoulder"]}]}
    ]})
    event = gesture.update({Hand.LEFT: sample(Hand.LEFT, 1, 35), Hand.RIGHT: sample(Hand.RIGHT, 1, 36)})
    assert event.phase == GesturePhase.PREPARED
    right = SensorSample(hand=Hand.RIGHT, timestamp_ns=2, gyro_dps=Vector3(-190, 0, 0), buttons=frozenset({"shoulder"}))
    event = gesture.update({Hand.LEFT: sample(Hand.LEFT, 2, 35, -180), Hand.RIGHT: right})
    assert event.phase == GesturePhase.RELEASE_DETECTED


def test_macro_deadlines_and_reset():
    state = VirtualState(); runner = MacroRunner(state)
    runner.start({"steps": [{"type": "button_press", "button": "a"}, {"type": "button_release", "button": "a", "delay_ms": 50}]}, 100)
    runner.tick(100); assert "a" in state.buttons
    runner.tick(49_999_999); assert "a" in state.buttons
    runner.tick(50_000_100); assert "a" not in state.buttons
    state.buttons.add("b"); runner.cancel_all(); assert not state.buttons


def test_xinput_axis_edges():
    assert VGamepadXbox360.axis(-1) == -32768
    assert VGamepadXbox360.axis(0) == 0
    assert VGamepadXbox360.axis(1) == 32767


def test_sdl_axis_normalization_edges():
    assert SdlJoyConService._axis(-32768) == -1
    assert SdlJoyConService._axis(0) == 0
    assert SdlJoyConService._axis(32767) == 1


def test_disconnect_emergency_resets_output():
    profile = {"filtering": {}, "mappings": [], "gestures": [], "macros": []}
    output = NullVirtualGamepad(); engine = MappingEngine(profile, output, DiagnosticsService())
    engine.state.buttons.add("a"); output.apply(engine.state)
    engine.process(SensorSample(hand=Hand.LEFT, connected=False))
    assert not engine.state.buttons
    assert not output.last_state.buttons


def test_calibration_round_trip_payload():
    profile = {"filtering": {}, "mappings": [], "gestures": [], "macros": [], "calibration": {"left": {"gyro_bias": {"x": 1, "y": 2, "z": 3}, "neutral_orientation": {"x": 4, "y": 5, "z": 6}}}}
    engine = MappingEngine(profile, NullVirtualGamepad(), DiagnosticsService())
    assert engine.calibration_payload()["left"]["gyro_bias"]["z"] == 3


def test_rumble_bridge_scales_and_separates_hands():
    class RecordingDevices(JoyConDeviceService):
        def __init__(self): self.rumble_log = []
        def start(self, callback): pass
        def stop(self): pass
        def rumble(self, hand, low, high, duration_ms): self.rumble_log.append((hand, low, high, duration_ms))
    devices = RecordingDevices(); diagnostics = DiagnosticsService()
    bridge = RumbleBridge(devices, {"enabled": True, "scale": .5, "game_generated": True}, diagnostics)
    bridge.game_rumble(255, 128); sleep(.03); bridge.close()
    assert devices.rumble_log[0][0] == Hand.LEFT and devices.rumble_log[0][1] == .5
    assert devices.rumble_log[1][0] == Hand.RIGHT and .24 < devices.rumble_log[1][1] < .26


def test_mapper_editor_accepts_generic_staged_combination():
    validate_entry("gestures", {"id": "combo", "type": "staged", "stages": [{"conditions": [
        {"controller": "left", "field": "acceleration_g", "axis": "z", "min": 1.2},
        {"controller": "right", "field": "gyro_dps", "axis": "y", "max": -100, "buttons_held": ["a"]}
    ]}]})


def test_recorded_motion_derives_human_editable_condition():
    samples = [SensorSample(hand=Hand.RIGHT, timestamp_ns=i, gyro_dps=Vector3(0, 0, 0)) for i in range(30)]
    samples += [SensorSample(hand=Hand.RIGHT, timestamp_ns=30 + i, gyro_dps=Vector3(0, -40 * i, 0)) for i in range(1, 8)]
    conditions, report = MotionRecorderDialog._analyze(samples, "right")
    assert conditions[0]["controller"] == "right"
    assert conditions[0]["axis"] == "y"
    assert conditions[0]["max"] < -100
    assert "RIGHT" in report


def test_recorded_motion_rejects_dead_sensor_stream():
    samples = [SensorSample(hand=Hand.LEFT, timestamp_ns=i) for i in range(50)]
    try: MotionRecorderDialog._analyze(samples, "left")
    except ValueError as exc: assert "no clear motion" in str(exc)
    else: raise AssertionError("dead gyro stream should not create a gesture")


def test_macro_recorder_extracts_button_press_order():
    samples = [SensorSample(hand=Hand.LEFT, timestamp_ns=1),
        SensorSample(hand=Hand.LEFT, timestamp_ns=2, buttons=frozenset({"a"})),
        SensorSample(hand=Hand.LEFT, timestamp_ns=3),
        SensorSample(hand=Hand.RIGHT, timestamp_ns=4, buttons=frozenset({"shoulder"}))]
    stages = XboxInputSurface._button_stages(samples)
    assert [stage["conditions"][0]["button_pressed"] for stage in stages] == ["a", "shoulder"]


def test_prefilled_xbox_targets_generate_analog_outputs():
    assert XboxInputSurface._output_steps("left_trigger")[0] == {"type": "left_trigger", "value": 1}
    assert XboxInputSurface._output_steps("right_stick_left")[0] == {"type": "right_stick", "x": -1, "y": 0}


def test_buttons_held_throughout_ignores_early_release():
    held = XboxInputSurface._buttons_held_throughout([
        SensorSample(hand=Hand.RIGHT, timestamp_ns=1, buttons=frozenset({"a"})),
        SensorSample(hand=Hand.RIGHT, timestamp_ns=2, buttons=frozenset({"a"})),
        SensorSample(hand=Hand.RIGHT, timestamp_ns=3, buttons=frozenset()),
    ])
    assert held == {}
    held = XboxInputSurface._buttons_held_throughout([
        SensorSample(hand=Hand.RIGHT, timestamp_ns=1, buttons=frozenset({"a"})),
        SensorSample(hand=Hand.RIGHT, timestamp_ns=2, buttons=frozenset({"a", "b"})),
        SensorSample(hand=Hand.RIGHT, timestamp_ns=3, buttons=frozenset({"a"})),
    ])
    assert held == {"right": {"a"}}


def test_recorded_button_plus_motion_requires_button_held_through_the_swing():
    gesture = StagedGesture({"id": "shot", "type": "staged", "stages": [
        {"name": "press x", "conditions": [{"controller": "right", "button_pressed": "x"}]},
        {"name": "recorded motion", "timeout_ms": 2000, "conditions": [
            {"controller": "right", "field": "gyro_dps", "axis": "y", "min": 150, "buttons_held": ["x"]}]},
    ]})
    assert gesture.update({Hand.RIGHT: SensorSample(hand=Hand.RIGHT, timestamp_ns=1)}) is None
    prepared = gesture.update({Hand.RIGHT: SensorSample(hand=Hand.RIGHT, timestamp_ns=2, buttons=frozenset({"x"}))})
    assert prepared.phase == GesturePhase.PREPARED
    # Button released before the swing: a later swing must not fire the action.
    miss = gesture.update({Hand.RIGHT: SensorSample(hand=Hand.RIGHT, timestamp_ns=3, gyro_dps=Vector3(0, 200, 0))})
    assert miss is None or miss.phase == GesturePhase.NEAR_MISS


def test_recorded_button_sequence_matches_press_edges_in_order():
    gesture = StagedGesture({"id": "buttons", "stages": [
        {"conditions": [{"controller": "left", "button_pressed": "a"}]},
        {"conditions": [{"controller": "left", "button_pressed": "b"}]},
    ]})
    assert gesture.update({Hand.LEFT: SensorSample(hand=Hand.LEFT, timestamp_ns=1)}) is None
    assert gesture.update({Hand.LEFT: SensorSample(hand=Hand.LEFT, timestamp_ns=2, buttons=frozenset({"a"}))}).phase == GesturePhase.PREPARED
    assert gesture.update({Hand.LEFT: SensorSample(hand=Hand.LEFT, timestamp_ns=3)}) is None
    assert gesture.update({Hand.LEFT: SensorSample(hand=Hand.LEFT, timestamp_ns=4, buttons=frozenset({"b"}))}).phase == GesturePhase.RELEASE_DETECTED


def test_named_rumble_effect_plays_requested_pulse_bank():
    class RecordingDevices(JoyConDeviceService):
        def __init__(self): self.rumble_log = []
        def start(self, callback): pass
        def stop(self): pass
        def rumble(self, hand, low, high, duration_ms): self.rumble_log.append((hand, low, high, duration_ms))
    devices = RecordingDevices(); bridge = RumbleBridge(devices, {"enabled": True, "scale": 1, "mapper_feedback": True}, DiagnosticsService())
    bridge.play_effect({"id": "double", "intensity": .5, "duration_ms": 20, "pulses": 2, "gap_ms": 10, "side": "right"})
    sleep(.08); bridge.close()
    assert len(devices.rumble_log) == 2
    assert all(item[0] == Hand.RIGHT and item[1] == .5 for item in devices.rumble_log)


def test_motion_timeout_trims_leading_and_trailing_deadspace():
    samples = []
    for index in range(100):
        gyro = Vector3(180, 0, 0) if 40 <= index <= 55 else Vector3()
        samples.append(SensorSample(hand=Hand.RIGHT, timestamp_ns=index * 10_000_000, gyro_dps=gyro, acceleration_g=Vector3(0, 1, 0)))
    trimmed, active_ms = XboxInputSurface._trim_motion_deadspace(samples)
    assert 150 <= active_ms <= 160
    assert trimmed[0].timestamp_ns > samples[0].timestamp_ns
    assert trimmed[-1].timestamp_ns < samples[-1].timestamp_ns


def test_motion_timeout_rejects_all_deadspace():
    samples = [SensorSample(hand=Hand.RIGHT, timestamp_ns=index * 10_000_000, acceleration_g=Vector3(0, 1, 0)) for index in range(100)]
    try: XboxInputSurface._trim_motion_deadspace(samples)
    except ValueError as exc: assert "no active motion" in str(exc)
    else: raise AssertionError("idle timeout should not become a gesture")


def test_richer_stepped_effect_respects_directional_routing():
    class RecordingDevices(JoyConDeviceService):
        def __init__(self): self.rumble_log = []
        def start(self, callback): pass
        def stop(self): pass
        def rumble(self, hand, low, high, duration_ms): self.rumble_log.append((hand, low, duration_ms))
    devices = RecordingDevices(); bridge = RumbleBridge(devices, {"enabled": True, "scale": 1}, DiagnosticsService())
    bridge.play_effect({"id": "ramp", "side": "left", "steps": [{"intensity": .2, "duration_ms": 10, "gap_ms": 5}, {"intensity": .6, "duration_ms": 20}]})
    sleep(.05); bridge.close()
    assert devices.rumble_log == [(Hand.LEFT, .2, 10), (Hand.LEFT, .6, 20)]


def test_generic_xbox_recipe_bank_includes_game_style_combinations():
    double = XboxInputSurface._output_steps("x_double")
    assert [step["type"] for step in double] == ["button_press", "button_release", "button_press", "button_release"]
    combo = XboxInputSurface._output_steps("rt_x")
    assert combo[0] == {"type": "right_trigger", "value": 1}
    assert combo[1] == {"type": "button_press", "button": "x"}
    rhythm = XboxInputSurface._output_steps("right_stick_down_up")
    assert rhythm[0]["y"] == -1 and rhythm[1]["y"] == 1
    rotation = XboxInputSurface._output_steps("right_stick_clockwise")
    assert len(rotation) == 9 and rotation[-1]["x"] == rotation[-1]["y"] == 0


def test_same_xbox_action_variants_keep_independent_rumble_routes():
    recognized = []
    profile = {"filtering": {}, "mappings": [], "macros": [], "gestures": [
        {"id": "pass-left", "type": "staged", "variant_name": "Left-hand pass", "xbox_target": "a",
            "feedback_effect": "soft-click", "feedback_side": "left", "stages": [{"conditions": [
                {"controller": "left", "button_pressed": "shoulder"}]}]},
        {"id": "pass-right", "type": "staged", "variant_name": "Right-hand pass", "xbox_target": "a",
            "feedback_effect": "strong-thump", "feedback_side": "right", "stages": [{"conditions": [
                {"controller": "right", "button_pressed": "shoulder"}]}]},
    ]}
    engine = MappingEngine(profile, NullVirtualGamepad(), DiagnosticsService(), lambda definition, _: recognized.append(
        (definition["variant_name"], definition["feedback_effect"], definition["feedback_side"])))
    engine.process(SensorSample(hand=Hand.LEFT, timestamp_ns=1))
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=2))
    engine.process(SensorSample(hand=Hand.LEFT, timestamp_ns=3, buttons=frozenset({"shoulder"})))
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=4, buttons=frozenset({"shoulder"})))
    assert recognized == [("Left-hand pass", "soft-click", "left"), ("Right-hand pass", "strong-thump", "right")]


def test_left_stick_passthrough_mapping_shape_matches_engine():
    profile = {"filtering": {}, "gestures": [], "macros": [], "mappings": [{"id": "left-stick-passthrough",
        "enabled": True, "layer": "default", "source": {"type": "stick", "controller": "left"},
        "output": {"control": "left_stick"}}]}
    output = NullVirtualGamepad(); engine = MappingEngine(profile, output, DiagnosticsService())
    engine.process(SensorSample(hand=Hand.LEFT, timestamp_ns=1, stick_x=.25, stick_y=-.75))
    assert output.last_state.left_stick[0] > 0 and output.last_state.left_stick[1] < 0


def test_stick_passthrough_rotates_and_remains_analog_after_deadzone():
    source = {"rotation": "clockwise", "deadzone": .10}
    low = MappingEngine._stick_value(0, .25, source)
    high = MappingEngine._stick_value(0, .75, source)
    assert low[0] > 0 and low[1] == 0
    assert high[0] > low[0]
    assert MappingEngine._stick_value(.05, .02, source) == (0, 0)


def test_held_physical_stick_survives_other_hand_updates():
    profile = {"filtering": {}, "gestures": [], "macros": [], "mappings": [{"id": "left-stick-passthrough",
        "enabled": True, "source": {"type": "stick", "controller": "left", "rotation": "normal", "deadzone": 0},
        "output": {"control": "left_stick"}}]}
    output = NullVirtualGamepad(); engine = MappingEngine(profile, output, DiagnosticsService())
    engine.process(SensorSample(hand=Hand.LEFT, timestamp_ns=1, stick_x=0, stick_y=-.8))
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=2))
    assert output.last_state.left_stick == (0, -.8)


def test_motion_variant_holds_trigger_until_recorded_joycon_button_release():
    profile = {"filtering": {"alpha": 1}, "mappings": [], "macros": [{"id": "sprint", "steps": [
        {"type": "right_trigger", "value": 1}, {"type": "right_trigger", "value": 0, "delay_ms": 100}]}], "gestures": [{
        "id": "wrist-sprint", "type": "staged", "macro": "sprint", "xbox_target": "right_trigger",
        "hold_until_release": {"controller": "right", "button": "shoulder"}, "stages": [
            {"conditions": [{"controller": "right", "button_pressed": "shoulder"}]},
            {"conditions": [{"controller": "right", "field": "gyro_dps", "axis": "x", "min": 100, "buttons_held": ["shoulder"]}]},
        ]}]}
    output = NullVirtualGamepad(); engine = MappingEngine(profile, output, DiagnosticsService())
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=1))
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=2, buttons=frozenset({"shoulder"})))
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=3, buttons=frozenset({"shoulder"}), gyro_dps=Vector3(150, 0, 0)))
    assert output.last_state.right_trigger == 1
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=200_000_000, buttons=frozenset({"shoulder"})))
    assert output.last_state.right_trigger == 1
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=210_000_000))
    assert output.last_state.right_trigger == 0
