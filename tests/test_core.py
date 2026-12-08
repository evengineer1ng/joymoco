import math
from joymoco.calibration import SensorCalibrationService, SensorFilterPipeline
from joymoco.gestures import GesturePhase, StagedGesture
from joymoco.macro import MacroRunner
from joymoco.model import Hand, SensorSample, Vector3, VirtualState
from joymoco.output import VGamepadXbox360
from joymoco.devices import SdlJoyConService
from joymoco.diagnostics import DiagnosticsService
from joymoco.engine import MappingEngine, POSE_VECTORS
from joymoco.output import NullVirtualGamepad
from joymoco.pointer import PointerMode
from joymoco.haptics import RumbleBridge
from joymoco.devices import JoyConDeviceService
from time import sleep
from joymoco.editor import MotionRecorderDialog, XboxInputSurface, VariantManagerDialog, validate_entry, CONTROLLERS
from joymoco.rig import RawRigDevice, auto_rig_config, combine_rig


def sample(hand, ns, orientation=0, gyro=0):
    return SensorSample(hand=hand, timestamp_ns=ns, orientation_deg=Vector3(orientation, 0, 0), gyro_dps=Vector3(gyro, 0, 0))


class MouseSpy:
    def __init__(self): self.moves, self.buttons = [], []
    def move(self, dx, dy): self.moves.append((dx, dy))
    def button(self, name, pressed): self.buttons.append((name, pressed))


def test_pointer_captures_a_fresh_neutral_without_moving_on_each_hold():
    mouse = MouseSpy(); config = {"enabled": True, "bindings": {"hold": {"controller": "right", "button": "home"}},
        "axes": ["x", "y"], "sensitivity_x": 10, "sensitivity_y": 10, "deadzone_deg": 0,
        "smoothing": 0, "max_velocity": 100000, "response_curve": 1}
    pointer = PointerMode(config, mouse)
    pointer.update(SensorSample(Hand.RIGHT, 1_000_000_000, buttons=frozenset({"home"}), orientation_deg=Vector3(30, 20, 0)))
    assert mouse.moves == [(0, 0)]  # activation neither moves nor warps
    pointer.update(SensorSample(Hand.RIGHT, 1_100_000_000, buttons=frozenset({"home"}), orientation_deg=Vector3(35, 17, 0)))
    assert mouse.moves[-1] == (50, -30)
    pointer.update(SensorSample(Hand.RIGHT, 1_200_000_000, orientation_deg=Vector3(35, 17, 0)))
    assert not pointer.active
    pointer.update(SensorSample(Hand.RIGHT, 1_300_000_000, buttons=frozenset({"home"}), orientation_deg=Vector3(100, 80, 0)))
    assert mouse.moves[-1] == (0, 0)  # current pose is the new center, not the old one


def test_pointer_clicks_are_active_only_during_hold_and_bound_inputs_are_consumed():
    mouse = MouseSpy(); config = {"enabled": True, "bindings": {
        "hold": {"controller": "right", "button": "sl"}, "left": {"controller": "right", "button": "zr"}},
        "axes": ["x", "y"], "deadzone_deg": 1, "smoothing": 0}
    pointer = PointerMode(config, mouse)
    outside = SensorSample(Hand.RIGHT, 1, buttons=frozenset({"zr"}))
    assert pointer.update(outside) == set() and mouse.buttons == []
    active = SensorSample(Hand.RIGHT, 2, buttons=frozenset({"sl", "zr"}))
    consumed = pointer.update(active)
    assert consumed == {"sl", "zr"} and mouse.buttons == [("left", True)]
    assert pointer.mask(active, consumed).buttons == frozenset()
    pointer.update(SensorSample(Hand.RIGHT, 3, buttons=frozenset()))
    assert mouse.buttons[-1] == ("left", False)


def test_pointer_overlay_consumes_only_its_bindings_from_normal_mapping():
    profile = {"filtering": {"alpha": 1}, "pointer_mode": {"enabled": True, "bindings": {
        "hold": {"controller": "right", "button": "home"}, "left": {"controller": "right", "button": "zr"}},
        "axes": ["x", "y"], "smoothing": 0}, "mappings": [
        {"id": "click-ordinary", "source": {"type": "button", "controller": "right", "button": "zr"}, "output": {"button": "a"}},
        {"id": "unrelated", "source": {"type": "button", "controller": "right", "button": "sr"}, "output": {"button": "b"}}],
        "gestures": [], "macros": []}
    mouse = MouseSpy(); engine = MappingEngine(profile, NullVirtualGamepad(), DiagnosticsService(), mouse_output=mouse)
    engine.process(SensorSample(Hand.RIGHT, 1, buttons=frozenset({"home", "zr", "sr"})))
    assert engine.state.buttons == {"b"}
    assert mouse.buttons == [("left", True)]
    engine.process(SensorSample(Hand.RIGHT, 2, buttons=frozenset({"zr", "sr"})))
    assert mouse.buttons[-1] == ("left", False)
    assert engine.state.buttons == {"a", "b"}  # ordinary mapping resumes immediately


def test_hand_enum_supports_up_to_four_joycons():
    assert {"left", "right", "primary", "left_leg", "right_leg"}.issubset({hand.value for hand in Hand})


def test_hand_enum_supports_a_plain_gamepad_controller():
    assert Hand.CONTROLLER.value == "controller"
    assert "controller" in CONTROLLERS


def test_calibration_and_filter_pass_through_second_stick_and_triggers():
    raw = SensorSample(hand=Hand.CONTROLLER, stick2_x=.4, stick2_y=-.2, trigger_left=.6, trigger_right=.9)
    calibrated = SensorCalibrationService().apply(raw)
    assert (calibrated.stick2_x, calibrated.stick2_y) == (.4, -.2)
    assert (calibrated.trigger_left, calibrated.trigger_right) == (.6, .9)
    filtered = SensorFilterPipeline().apply(calibrated)
    assert (filtered.stick2_x, filtered.stick2_y) == (.4, -.2)
    assert (filtered.trigger_left, filtered.trigger_right) == (.6, .9)


def test_engine_passes_through_a_plain_controller_automatically():
    profile = {"filtering": {}, "mappings": [], "gestures": [], "macros": []}
    output = NullVirtualGamepad(); engine = MappingEngine(profile, output, DiagnosticsService())
    engine.process(SensorSample(hand=Hand.CONTROLLER, buttons=frozenset({"a", "lb"}),
        stick_x=.5, stick_y=-.3, stick2_x=.2, stick2_y=.4, trigger_left=.6, trigger_right=.9))
    assert engine.state.buttons == {"a", "lb"}
    assert engine.state.left_stick == (.5, -.3)
    assert engine.state.right_stick == (.2, .4)
    assert engine.state.left_trigger == .6 and engine.state.right_trigger == .9
    engine.process(SensorSample(hand=Hand.CONTROLLER, buttons=frozenset(), stick_x=0, stick_y=0))
    assert engine.state.buttons == set()


def test_gated_gyro_analog_ramps_a_trigger_between_base_and_max():
    profile = {"filtering": {"alpha": 1}, "gestures": [], "macros": [], "mappings": [{
        "id": "sprint-ramp", "enabled": True, "layer": "default",
        "source": {"type": "gyro_analog", "controller": "right_leg", "field": "gyro_dps", "axis": "x",
            "scale": .0025, "base": 0.5, "max": 1.0,
            "gate": {"controller": "controller", "field": "trigger_right", "min": 0.15}},
        "output": {"control": "right_trigger"},
    }]}
    output = NullVirtualGamepad(); engine = MappingEngine(profile, output, DiagnosticsService())
    engine.process(SensorSample(hand=Hand.CONTROLLER, timestamp_ns=1, trigger_right=0.0))
    engine.process(SensorSample(hand=Hand.RIGHT_LEG, timestamp_ns=2, gyro_dps=Vector3(400, 0, 0)))
    assert engine.state.right_trigger == 0.0  # gate closed (RT not held): no ramp, trigger stays neutral
    engine.process(SensorSample(hand=Hand.CONTROLLER, timestamp_ns=3, trigger_right=1.0))
    assert engine.state.right_trigger == 1.0  # gate open + full leg hustle already cached: base ramps to max
    engine.process(SensorSample(hand=Hand.RIGHT_LEG, timestamp_ns=4, gyro_dps=Vector3(0, 0, 0)))
    assert engine.state.right_trigger == 0.5  # gate still open, legs idle: floor at base


def test_gated_gyro_analog_ramps_using_recorded_floor_and_peak():
    profile = {"filtering": {"alpha": 1}, "gestures": [], "macros": [], "mappings": [{
        "id": "sprint-ramp", "enabled": True, "layer": "default",
        "source": {"type": "gyro_analog", "controller": "right_leg", "field": "gyro_dps", "axis": "x",
            "floor": 80.0, "peak": 320.0, "base": 0.5, "max": 1.0,
            "gate": {"controller": "controller", "field": "trigger_right", "min": 0.2}},
        "output": {"control": "right_trigger"},
    }]}
    output = NullVirtualGamepad(); engine = MappingEngine(profile, output, DiagnosticsService())
    engine.process(SensorSample(hand=Hand.CONTROLLER, timestamp_ns=1, trigger_right=1.0))
    engine.process(SensorSample(hand=Hand.RIGHT_LEG, timestamp_ns=2, gyro_dps=Vector3(80, 0, 0)))
    assert engine.state.right_trigger == .5  # at the recorded floor: base only
    engine.process(SensorSample(hand=Hand.RIGHT_LEG, timestamp_ns=3, gyro_dps=Vector3(320, 0, 0)))
    assert engine.state.right_trigger == 1.0  # at the recorded peak: full ramp
    engine.process(SensorSample(hand=Hand.RIGHT_LEG, timestamp_ns=4, gyro_dps=Vector3(200, 0, 0)))
    assert abs(engine.state.right_trigger - .75) < 1e-9  # halfway between floor and peak


def test_gyro_analog_button_gate_drives_a_stick_axis_only_while_held():
    profile = {"filtering": {"alpha": 1}, "gestures": [], "macros": [], "mappings": [{
        "id": "dangle-x", "enabled": True, "layer": "default",
        "source": {"type": "gyro_analog", "controller": "right", "field": "orientation_deg", "axis": "x",
            "scale": 0.02, "gate": {"controller": "right", "button": "sl"}},
        "output": {"control": "right_stick", "axis": "x"},
    }]}
    output = NullVirtualGamepad(); engine = MappingEngine(profile, output, DiagnosticsService())
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=1, orientation_deg=Vector3(50, 0, 0), buttons=frozenset()))
    assert engine.state.right_stick == (0.0, 0.0)  # gate closed (SL not held): no-op
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=2, orientation_deg=Vector3(50, 0, 0), buttons=frozenset({"sl"})))
    assert abs(engine.state.right_stick[0] - 1.0) < 1e-9  # gate open: 50 * 0.02 = 1.0
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=3, orientation_deg=Vector3(50, 0, 0), buttons=frozenset()))
    assert abs(engine.state.right_stick[0] - 1.0) < 1e-9  # gate closed again: holds last value, doesn't snap back


def _pose_profile(rotation: str = "normal") -> dict:
    return {"filtering": {"alpha": 1}, "gestures": [], "macros": [], "mappings": [{
        "id": "dangle", "enabled": True, "layer": "default",
        "source": {"type": "pose_stick", "controller": "right", "field": "orientation_deg", "axes": ["x", "y"],
            "rotation": rotation, "gate": {"controller": "right", "button": "sl"},
            "poses": {"left": [-40.0, 0.0], "right": [40.0, 0.0], "down": [0.0, -40.0]}},
        "output": {"control": "right_stick"},
    }]}


def test_pose_stick_disengages_to_neutral_the_instant_the_gate_is_released():
    output = NullVirtualGamepad(); engine = MappingEngine(_pose_profile(), output, DiagnosticsService())
    held = frozenset({"sl"})
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=1, orientation_deg=Vector3(0, 0, 0), buttons=held))
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=2, orientation_deg=Vector3(40, 0, 0), buttons=held))
    assert engine.state.right_stick == (1.0, 0.0)  # closest recorded pose is "right"
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=3, orientation_deg=Vector3(40, 0, 0), buttons=frozenset()))
    assert engine.state.right_stick == (0.0, 0.0)  # gate released: disengages instantly, no held-last-value


def test_pose_stick_stops_overriding_right_stick_after_the_release_tick():
    # The zero-on-release must be a one-time edge, not a standing override — otherwise pose_stick
    # permanently stomps right_stick to (0, 0) on every tick the gate isn't held (nearly always),
    # breaking anything else that wants to drive the right stick, like physical stick passthrough or a
    # discrete shooting gesture that reads right stick position.
    output = NullVirtualGamepad(); engine = MappingEngine(_pose_profile(), output, DiagnosticsService())
    held = frozenset({"sl"})
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=1, orientation_deg=Vector3(0, 0, 0), buttons=held))
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=2, orientation_deg=Vector3(40, 0, 0), buttons=held))
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=3, orientation_deg=Vector3(40, 0, 0), buttons=frozenset()))
    assert engine.state.right_stick == (0.0, 0.0)  # falling edge: zeroed once
    engine.state.right_stick = (0.3, -0.6)  # simulate something else now driving the stick
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=4, orientation_deg=Vector3(40, 0, 0), buttons=frozenset()))
    assert engine.state.right_stick == (0.3, -0.6)  # still released: must not be touched again


def test_pose_stick_recenters_fresh_on_every_new_gate_press():
    # The rest position is captured at the instant of each press, not from calibration-time — so holding
    # the button again from a *different* physical rest orientation should still read as neutral.
    output = NullVirtualGamepad(); engine = MappingEngine(_pose_profile(), output, DiagnosticsService())
    held = frozenset({"sl"})
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=1, orientation_deg=Vector3(0, 0, 0), buttons=held))
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=2, orientation_deg=Vector3(40, 0, 0), buttons=held))
    assert engine.state.right_stick == (1.0, 0.0)
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=3, orientation_deg=Vector3(40, 0, 0), buttons=frozenset()))
    # Second hold starts from a completely different physical orientation (100° instead of 0°) — since
    # that's the new "press" instant, it should register as neutral again, not as some huge deflection.
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=4, orientation_deg=Vector3(100, 0, 0), buttons=held))
    assert engine.state.right_stick == (0.0, 0.0)
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=5, orientation_deg=Vector3(140, 0, 0), buttons=held))
    assert engine.state.right_stick == (1.0, 0.0)  # +40° from the new center: "right" again


def test_pose_stick_picks_the_nearest_recorded_pose():
    output = NullVirtualGamepad(); engine = MappingEngine(_pose_profile(), output, DiagnosticsService())
    held = frozenset({"sl"})
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=1, orientation_deg=Vector3(0, 0, 0), buttons=held))
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=2, orientation_deg=Vector3(0, -40, 0), buttons=held))
    assert engine.state.right_stick == (0.0, -1.0)  # closest to the recorded "down" pose
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=3, orientation_deg=Vector3(3, -2, 0), buttons=held))
    assert engine.state.right_stick == (0.0, 0.0)  # closer to neutral than to any recorded pose


def test_pose_stick_neutral_bias_makes_it_harder_to_leave_center():
    # Plain nearest-neighbor (bias 1.0) puts the neutral/pose boundary at the halfway point to every
    # pose, which reads as "way too eager" to leave center for the slightest tilt. neutral_bias > 1
    # shrinks neutral's effective distance so a pose needs genuine commitment, not just a slight lean.
    profile = {"filtering": {"alpha": 1}, "gestures": [], "macros": [], "mappings": [{
        "id": "dangle", "enabled": True, "layer": "default",
        "source": {"type": "pose_stick", "controller": "right", "field": "orientation_deg", "axes": ["x", "y"],
            "neutral_bias": 2.0, "gate": {"controller": "right", "button": "sl"}, "poses": {"right": [40.0, 0.0]}},
        "output": {"control": "right_stick"},
    }]}
    output = NullVirtualGamepad(); engine = MappingEngine(profile, output, DiagnosticsService())
    held = frozenset({"sl"})
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=1, orientation_deg=Vector3(0, 0, 0), buttons=held))
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=2, orientation_deg=Vector3(25, 0, 0), buttons=held))
    assert engine.state.right_stick == (0.0, 0.0)  # 62.5% of the way to "right": still reads as neutral
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=3, orientation_deg=Vector3(35, 0, 0), buttons=held))
    assert engine.state.right_stick == (1.0, 0.0)  # 87.5% of the way: clearly committed, now registers


def test_pose_stick_rotation_applies_to_the_classified_output():
    output = NullVirtualGamepad(); engine = MappingEngine(_pose_profile("clockwise"), output, DiagnosticsService())
    held = frozenset({"sl"})
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=1, orientation_deg=Vector3(0, 0, 0), buttons=held))
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=2, orientation_deg=Vector3(40, 0, 0), buttons=held))
    # "right" is (1, 0); rotated 90° clockwise (x, y = y, -x) becomes (0, -1).
    assert engine.state.right_stick == (0.0, -1.0)


def test_pose_stick_anchor_subtracts_a_second_hand_so_shared_rotation_cancels():
    # anchor cancels rotation both hands pick up together (e.g. the whole body/torso turning) so only
    # the hands' motion relative to each other drives the pose, no matter how large the shared part is.
    profile = {"filtering": {"alpha": 1}, "gestures": [], "macros": [], "mappings": [{
        "id": "dangle", "enabled": True, "layer": "default",
        "source": {"type": "pose_stick", "controller": "left", "field": "orientation_deg", "axes": ["x", "y"],
            "anchor": {"controller": "right"}, "gate": {"controller": "right", "button": "sl"},
            "poses": {"right": [40.0, 0.0]}},
        "output": {"control": "right_stick"},
    }]}
    output = NullVirtualGamepad(); engine = MappingEngine(profile, output, DiagnosticsService())
    held = frozenset({"sl"})
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=1, orientation_deg=Vector3(0, 0, 0), buttons=held))
    engine.process(SensorSample(hand=Hand.LEFT, timestamp_ns=2, orientation_deg=Vector3(0, 0, 0), buttons=frozenset()))
    assert engine.state.right_stick == (0.0, 0.0)  # press instant: relative center recorded as (0, 0)
    # Both hands rotate together by 500° (a huge shared/body turn), plus the left hand leans an
    # additional 40° relative to the right — only that relative 40° should register.
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=3, orientation_deg=Vector3(500, 0, 0), buttons=held))
    engine.process(SensorSample(hand=Hand.LEFT, timestamp_ns=4, orientation_deg=Vector3(540, 0, 0), buttons=frozenset()))
    assert engine.state.right_stick == (1.0, 0.0)


def test_up_diagonal_poses_lean_mostly_horizontal_not_a_full_45_degrees():
    # up_left/up_right must carry less vertical component than the down diagonals, since a full 45°
    # diagonal's Y was enough to cross a game's own "flick up = shoot" threshold — plain "up" was
    # deliberately never a pose here, so up_left/up_right shouldn't accidentally read as one.
    up_angle = math.degrees(math.atan2(POSE_VECTORS["up_right"][1], POSE_VECTORS["up_right"][0]))
    down_angle = math.degrees(math.atan2(-POSE_VECTORS["down_right"][1], POSE_VECTORS["down_right"][0]))
    assert up_angle < down_angle
    assert abs(math.hypot(*POSE_VECTORS["up_left"]) - 1.0) < 1e-4
    assert POSE_VECTORS["up_left"] == (-POSE_VECTORS["up_right"][0], POSE_VECTORS["up_right"][1])


def test_hustle_gate_detection_finds_the_held_trigger_not_a_joycon():
    samples = ([SensorSample(hand=Hand.CONTROLLER, timestamp_ns=i, trigger_right=.9, connected=True) for i in range(15)]
        + [SensorSample(hand=Hand.RIGHT_LEG, timestamp_ns=i, gyro_dps=Vector3(150, 0, 0), connected=True) for i in range(15)])
    assert XboxInputSurface._detect_trigger_gate(samples) == ("controller", "trigger_right")


def test_hustle_gate_detection_requires_the_trigger_held_throughout():
    samples = [SensorSample(hand=Hand.CONTROLLER, timestamp_ns=i, trigger_right=.9 if i < 10 else 0.0) for i in range(15)]
    assert XboxInputSurface._detect_trigger_gate(samples) is None


def test_hustle_gate_detection_tolerates_reaction_time_at_the_start():
    # Requiring the trigger held for literally every sample used to fail almost any real recording,
    # since a human reacting to the "RECORDING" status text always misses the first ~10-20% of frames.
    samples = [SensorSample(hand=Hand.CONTROLLER, timestamp_ns=i, trigger_right=0.0 if i < 3 else .9) for i in range(20)]
    assert XboxInputSurface._detect_trigger_gate(samples) == ("controller", "trigger_right")


def test_detect_button_gate_finds_the_held_button():
    samples = [SensorSample(hand=Hand.RIGHT, timestamp_ns=i, buttons=frozenset({"sl"}), connected=True) for i in range(15)]
    assert XboxInputSurface._detect_button_gate(samples) == ("right", "sl")


def test_detect_button_gate_requires_held_throughout():
    samples = [SensorSample(hand=Hand.RIGHT, timestamp_ns=i, buttons=frozenset({"sl"}) if i < 5 else frozenset(), connected=True) for i in range(15)]
    assert XboxInputSurface._detect_button_gate(samples) is None




def test_dominant_gyro_prefers_a_leg_slot_over_a_bigger_hand_swing():
    samples = ([SensorSample(hand=Hand.RIGHT, timestamp_ns=i, gyro_dps=Vector3(900, 0, 0), connected=True) for i in range(15)]
        + [SensorSample(hand=Hand.RIGHT_LEG, timestamp_ns=i, gyro_dps=Vector3(200, 0, 0), connected=True) for i in range(15)])
    hand, axis, amplitude = XboxInputSurface._dominant_gyro(samples, exclude="controller")
    assert hand == "right_leg" and axis == "x" and amplitude == 200


def test_dominant_gyro_with_two_legs_picks_the_one_that_charged_not_the_bigger_spike():
    # A planting/balancing leg can register a bigger raw spike than the actual kicking leg while barely
    # differing from its own soft-kick baseline. Ranking on raw amplitude alone used to let it win a
    # power-shot recording purely on incidental motion, mislabeling the kick as the wrong leg.
    baseline = ([SensorSample(hand=Hand.RIGHT_LEG, timestamp_ns=i, gyro_dps=Vector3(280, 0, 0), connected=True) for i in range(15)]
        + [SensorSample(hand=Hand.LEFT_LEG, timestamp_ns=i, gyro_dps=Vector3(10, 0, 0), connected=True) for i in range(15)])
    strong = ([SensorSample(hand=Hand.RIGHT_LEG, timestamp_ns=i, gyro_dps=Vector3(300, 0, 0), connected=True) for i in range(15)]
        + [SensorSample(hand=Hand.LEFT_LEG, timestamp_ns=i, gyro_dps=Vector3(150, 0, 0), connected=True) for i in range(15)])
    hand, axis, amplitude = XboxInputSurface._dominant_gyro(strong, exclude="controller", baseline=baseline)
    assert hand == "left_leg" and axis == "x" and amplitude == 150


def test_macro_delay_ms_interpolates_between_power_min_and_max():
    scaled = {"button": "b", "power_delay_ms": {"min": 90, "max": 450}}
    assert MacroRunner._delay_ms(scaled, 0.0) == 90
    assert MacroRunner._delay_ms(scaled, 1.0) == 450
    assert MacroRunner._delay_ms(scaled, 0.5) == 270
    assert MacroRunner._delay_ms({"button": "b", "delay_ms": 100}, 0.7) == 100  # unaffected without power_delay_ms


def test_staged_gesture_reports_kick_magnitude_from_recorded_floor_and_peak():
    stage = {"conditions": [{"controller": "right_leg", "field": "gyro_dps", "axis": "x", "power_floor": 80, "power_peak": 320}]}
    at_floor = {Hand.RIGHT_LEG: SensorSample(hand=Hand.RIGHT_LEG, gyro_dps=Vector3(80, 0, 0))}
    at_peak = {Hand.RIGHT_LEG: SensorSample(hand=Hand.RIGHT_LEG, gyro_dps=Vector3(320, 0, 0))}
    at_mid = {Hand.RIGHT_LEG: SensorSample(hand=Hand.RIGHT_LEG, gyro_dps=Vector3(200, 0, 0))}
    assert StagedGesture._stage_magnitude(stage, at_floor) == 0.0
    assert StagedGesture._stage_magnitude(stage, at_peak) == 1.0
    assert abs(StagedGesture._stage_magnitude(stage, at_mid) - 0.5) < 1e-9
    uncalibrated = {"conditions": [{"controller": "right_leg", "field": "gyro_dps", "axis": "x", "min": 60}]}
    assert StagedGesture._stage_magnitude(uncalibrated, at_mid) == 1.0  # no power_peak: full magnitude, unaffected


def _power_shot_profile() -> dict:
    return {"filtering": {"alpha": 1}, "mappings": [], "macros": [{"id": "power-out", "steps": [
        {"type": "button_press", "button": "b"},
        {"type": "button_release", "button": "b", "power_delay_ms": {"min": 90, "max": 450}}]}],
        "gestures": [{"id": "power-shot", "type": "staged", "macro": "power-out", "stages": [
            {"conditions": [{"controller": "right", "button_pressed": "b"}]},
            {"conditions": [{"controller": "right_leg", "field": "gyro_dps", "axis": "x", "min": 60,
                "power_floor": 80, "power_peak": 320}], "timeout_ms": 2000},
        ]}]}


def test_power_shot_soft_kick_gives_a_short_button_hold():
    output = NullVirtualGamepad(); engine = MappingEngine(_power_shot_profile(), output, DiagnosticsService())
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=1))
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=2, buttons=frozenset({"b"})))
    engine.process(SensorSample(hand=Hand.RIGHT_LEG, timestamp_ns=3, gyro_dps=Vector3(80, 0, 0)))  # at floor: magnitude 0
    assert "b" in engine.state.buttons
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=3 + 80_000_000, buttons=frozenset({"b"})))
    assert "b" in engine.state.buttons  # 80ms in: still within the ~90ms soft hold
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=3 + 120_000_000, buttons=frozenset({"b"})))
    assert "b" not in engine.state.buttons  # past the soft hold: released


def test_power_shot_hard_kick_gives_a_long_button_hold():
    output = NullVirtualGamepad(); engine = MappingEngine(_power_shot_profile(), output, DiagnosticsService())
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=1))
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=2, buttons=frozenset({"b"})))
    engine.process(SensorSample(hand=Hand.RIGHT_LEG, timestamp_ns=3, gyro_dps=Vector3(320, 0, 0)))  # at peak: magnitude 1
    assert "b" in engine.state.buttons
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=3 + 120_000_000, buttons=frozenset({"b"})))
    assert "b" in engine.state.buttons  # 120ms in: well within the ~450ms hard hold


def test_new_profile_gets_default_rumble_effects_seeded():
    # A profile created via File -> New profile (or loaded without a rumble bank) must still get the
    # default effect bank, since the seeding used to only run once at XboxInputSurface construction and
    # never again on a later profile switch, leaving the "Recognition rumble" dropdown offering only "none".
    profile = {"mappings": [], "gestures": [], "macros": []}
    XboxInputSurface._seed_default_effects(profile)
    ids = {effect.get("id") for effect in profile["rumble_effects"]}
    assert {"subtle-tick", "soft-click", "confirm-double", "strong-thump", "warning-buzz",
        "heartbeat", "success-ramp", "ready-pulse"}.issubset(ids)
    # Re-seeding an already-populated profile must not duplicate entries.
    XboxInputSurface._seed_default_effects(profile)
    assert len(profile["rumble_effects"]) == len(ids)


def test_rumble_bridge_routes_to_a_plain_controller():
    class RecordingDevices(JoyConDeviceService):
        def __init__(self): self.rumble_log = []
        def start(self, callback): pass
        def stop(self): pass
        def rumble(self, hand, low, high, duration_ms): self.rumble_log.append((hand, low, high, duration_ms))
    devices = RecordingDevices(); bridge = RumbleBridge(devices, {"enabled": True, "scale": 1, "mapper_feedback": True}, DiagnosticsService())
    bridge.mapper_pulse(Hand.CONTROLLER, .4, 60); sleep(.03); bridge.close()
    assert devices.rumble_log == [(Hand.CONTROLLER, .4, .4, 60)]


def test_mapper_editor_accepts_leg_controllers():
    validate_entry("mappings", {"id": "leg-mapping", "source": {"type": "gyro_analog", "controller": "left_leg"}, "output": {"control": "left_stick"}})
    validate_entry("gestures", {"id": "leg-kick", "type": "staged", "stages": [{"conditions": [
        {"controller": "right_leg", "field": "gyro_dps", "axis": "y", "min": 150}
    ]}]})
    assert {"left_leg", "right_leg"}.issubset(CONTROLLERS)


def test_recorded_motion_accepts_an_explicit_controller_set():
    samples = [SensorSample(hand=Hand.LEFT_LEG, timestamp_ns=i, gyro_dps=Vector3(0, 0, 0)) for i in range(30)]
    samples += [SensorSample(hand=Hand.LEFT_LEG, timestamp_ns=30 + i, gyro_dps=Vector3(0, -40 * i, 0)) for i in range(1, 8)]
    conditions, report = MotionRecorderDialog._analyze(samples, {"left_leg"})
    assert conditions[0]["controller"] == "left_leg"
    assert "LEFT_LEG" in report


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


def test_emit_synthesizes_zl_zr_from_a_digital_style_trigger_axis():
    # A Joy-Con's ZL/ZR have no analog travel; bridged through a DS4-shaped virtual pad they arrive as a
    # fully-on/off L2/R2 axis with no separate button bit. Profiles built against real Joy-Con ZL/ZR
    # presses need those synthesized back from the trigger axis or they'd never fire.
    class FakeSdl:
        def SDL_GetGamepadSensorData(self, pad, kind, data, count): return True
        def SDL_GetGamepadPowerInfo(self, pad, battery_ref): pass
        def SDL_GetGamepadButton(self, pad, index): return False
        def SDL_GetGamepadAxis(self, pad, axis):
            if axis == SdlJoyConService.AXIS_LEFT_TRIGGER: return 32767
            if axis == SdlJoyConService.AXIS_RIGHT_TRIGGER: return 0
            return 0
        def SDL_GetNumGamepadTouchpads(self, pad): return 0

    service = object.__new__(SdlJoyConService)
    service._sdl = FakeSdl()
    service._orientation = {Hand.RIGHT: Vector3()}
    service._last_ns = {Hand.RIGHT: 0}
    service._sequence = 0
    captured = []
    service._callback = captured.append

    service._emit(Hand.RIGHT, pad=object())

    sample = captured[0]
    assert "zl" in sample.buttons and "zr" not in sample.buttons
    assert sample.trigger_left == 1.0 and sample.trigger_right == 0.0


def test_emit_synthesizes_sl_sr_from_a_ds4_touchpad_tap_zone():
    # A solo Joy-Con's SL/SR rail buttons have no DS4 equivalent, so a DS4-emulating bridge (e.g.
    # Switch2Connect) reports them as a touchpad tap on the left/right half instead of a plain button.
    # Fold that back into the same "sl"/"sr" names a directly-connected Joy-Con already reports.
    class FakeSdl:
        def SDL_GetGamepadSensorData(self, pad, kind, data, count): return True
        def SDL_GetGamepadPowerInfo(self, pad, battery_ref): pass
        def SDL_GetGamepadButton(self, pad, index): return False
        def SDL_GetGamepadAxis(self, pad, axis): return 0
        def SDL_GetNumGamepadTouchpads(self, pad): return 1
        def SDL_GetGamepadTouchpadFinger(self, pad, touchpad, finger, down_ptr, x_ptr, y_ptr, pressure_ptr):
            down_ptr.contents.value, x_ptr.contents.value, y_ptr.contents.value = True, 0.2, 0.5
            return True

    service = object.__new__(SdlJoyConService)
    service._sdl = FakeSdl()
    service._orientation = {Hand.RIGHT: Vector3()}
    service._last_ns = {Hand.RIGHT: 0}
    service._sequence = 0
    captured = []
    service._callback = captured.append

    service._emit(Hand.RIGHT, pad=object())

    assert captured[0].buttons == frozenset({"sl"})


def test_buttons_table_distinguishes_left_and_right_stick_click():
    # SDL button index 7 is the left stick click, 8 is the right stick click. A merged/dual-stick
    # device (e.g. a PS4/PS5 pad, or Switch2Connect's merged Joy-Con pair) can report either or both on
    # a single sample, so they need distinct names rather than collapsing onto one generic "stick".
    assert SdlJoyConService.BUTTONS[7] == "ls"
    assert SdlJoyConService.BUTTONS[8] == "rs"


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


def test_rumble_bridge_routes_leg_variants():
    class RecordingDevices(JoyConDeviceService):
        def __init__(self): self.rumble_log = []
        def start(self, callback): pass
        def stop(self): pass
        def rumble(self, hand, low, high, duration_ms): self.rumble_log.append((hand, low, high, duration_ms))
    devices = RecordingDevices(); bridge = RumbleBridge(devices, {"enabled": True, "scale": 1, "mapper_feedback": True}, DiagnosticsService())
    bridge.mapper_pulse(Hand.LEFT_LEG, .5, 100); sleep(.03)
    bridge.play_effect({"id": "kick", "intensity": .4, "duration_ms": 20, "pulses": 1, "gap_ms": 0, "side": "right_leg"}); sleep(.03)
    bridge.close()
    assert devices.rumble_log[0] == (Hand.LEFT_LEG, .5, .5, 100)
    assert devices.rumble_log[1][0] == Hand.RIGHT_LEG and devices.rumble_log[1][1] == .4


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


def test_derive_orientation_hold_uses_settled_tail_not_swing_velocity():
    # gyro_dps (velocity) goes back to ~0 the instant a swing stops, even while the pose is held — the
    # hold condition must come from orientation (a position), sampled from the settled tail of the raw
    # (untrimmed) capture, not from the trigger condition's own gyro axis/threshold.
    raw_samples = [SensorSample(hand=Hand.RIGHT, timestamp_ns=index * 50_000_000, orientation_deg=Vector3(0, 0, 0)) for index in range(30)]
    raw_samples += [SensorSample(hand=Hand.RIGHT, timestamp_ns=(1500 + index * 50) * 1_000_000, orientation_deg=Vector3(0, 150, 0)) for index in range(20)]
    conditions = [{"controller": "right", "field": "gyro_dps", "axis": "y", "min": 300.0}]
    hold = XboxInputSurface._derive_orientation_hold(raw_samples, conditions)
    assert hold == [{"controller": "right", "field": "orientation_deg", "axis": "y", "min": 67.5}]  # 150 * .45


def test_derive_orientation_hold_gives_up_when_the_tail_never_settled_away_from_neutral():
    raw_samples = [SensorSample(hand=Hand.RIGHT, timestamp_ns=index * 50_000_000, orientation_deg=Vector3(0, 0, 0)) for index in range(40)]
    conditions = [{"controller": "right", "field": "gyro_dps", "axis": "y", "min": 300.0}]
    assert XboxInputSurface._derive_orientation_hold(raw_samples, conditions) is None


def test_variant_manager_hold_text_handles_a_motion_derived_list_hold():
    # Real bug: the Variants dialog's refresh() assumed hold_until_release was always a {controller,
    # button} dict and did hold['controller'] unconditionally — a list-shaped motion hold raised
    # TypeError partway through the treeview loop, silently truncating it so newer variants never
    # rendered at all. _hold_text must handle both shapes without raising.
    assert VariantManagerDialog._hold_text(None) == "Timed"
    assert VariantManagerDialog._hold_text({"controller": "right", "button": "sl"}) == "right / sl"
    assert VariantManagerDialog._hold_text([{"controller": "right", "field": "orientation_deg", "axis": "y", "min": 10.0}]) == "Motion (right)"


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


def test_held_stick_direction_variant_stays_pushed_until_release_then_snaps_to_neutral():
    # A wind-up like a slapshot needs to be held in place (not an instant pulse-and-return): SR held
    # keeps the right stick pinned down, releasing SR snaps it straight back to neutral.
    profile = {"filtering": {"alpha": 1}, "mappings": [], "macros": [{"id": "windup", "steps": [
        {"type": "right_stick", "x": 0, "y": -1}, {"type": "right_stick", "x": 0, "y": 0, "delay_ms": 100}]}], "gestures": [{
        "id": "slapshot-windup", "type": "staged", "macro": "windup", "xbox_target": "right_stick_down",
        "hold_until_release": {"controller": "left", "button": "sr"}, "stages": [
            {"conditions": [{"controller": "left", "button_pressed": "sr"}]},
            {"conditions": [{"controller": "left", "field": "gyro_dps", "axis": "z", "max": -150, "buttons_held": ["sr"]}]},
        ]}]}
    output = NullVirtualGamepad(); engine = MappingEngine(profile, output, DiagnosticsService())
    engine.process(SensorSample(hand=Hand.LEFT, timestamp_ns=1))
    engine.process(SensorSample(hand=Hand.LEFT, timestamp_ns=2, buttons=frozenset({"sr"})))
    engine.process(SensorSample(hand=Hand.LEFT, timestamp_ns=3, buttons=frozenset({"sr"}), gyro_dps=Vector3(0, 0, -200)))
    assert engine.state.right_stick == (0.0, -1.0)  # windup fires: held in place, not a quick pulse
    engine.process(SensorSample(hand=Hand.LEFT, timestamp_ns=4, buttons=frozenset({"sr"})))
    assert engine.state.right_stick == (0.0, -1.0)  # still holding SR: stays pinned down
    engine.process(SensorSample(hand=Hand.LEFT, timestamp_ns=5, buttons=frozenset()))
    assert engine.state.right_stick == (0.0, 0.0)  # SR released: snaps back to neutral


def test_hold_mode_direction_variants_can_retrigger_repeatedly_without_releasing_the_gate():
    # Real bug report: press-and-hold the gate, sweep left (goes left), sweep right while still holding
    # (goes right) — then sweeping left again never went left again. Root cause was two-fold: (1) a
    # staged gesture's stage 0 is edge-triggered on the press, so once a direction fired and reset to
    # stage 0 it could never refire without a fresh press, which never comes while the gate stays held;
    # (2) even if it could refire, dict insertion order meant the *first*-fired direction, not the
    # *most recently* fired one, always won the final apply.
    profile = {"filtering": {"alpha": 1}, "mappings": [], "macros": [
        {"id": "sweep-left", "steps": [{"type": "right_stick", "x": -1, "y": 0}]},
        {"id": "sweep-right", "steps": [{"type": "right_stick", "x": 1, "y": 0}]},
    ], "gestures": [
        {"id": "sweep-left-gesture", "type": "staged", "macro": "sweep-left", "xbox_target": "right_stick_left",
            "hold_until_release": {"controller": "left", "button": "sr"}, "stages": [
                {"conditions": [{"controller": "left", "button_pressed": "sr"}]},
                {"conditions": [{"controller": "left", "field": "gyro_dps", "axis": "x", "max": -100, "buttons_held": ["sr"]}]}]},
        {"id": "sweep-right-gesture", "type": "staged", "macro": "sweep-right", "xbox_target": "right_stick_right",
            "hold_until_release": {"controller": "left", "button": "sr"}, "stages": [
                {"conditions": [{"controller": "left", "button_pressed": "sr"}]},
                {"conditions": [{"controller": "left", "field": "gyro_dps", "axis": "x", "min": 100, "buttons_held": ["sr"]}]}]},
    ]}
    output = NullVirtualGamepad(); engine = MappingEngine(profile, output, DiagnosticsService())
    held = frozenset({"sr"})
    engine.process(SensorSample(hand=Hand.LEFT, timestamp_ns=1))
    engine.process(SensorSample(hand=Hand.LEFT, timestamp_ns=2, buttons=held))  # press: both variants arm
    engine.process(SensorSample(hand=Hand.LEFT, timestamp_ns=300_000_000, buttons=held, gyro_dps=Vector3(-150, 0, 0)))
    assert engine.state.right_stick == (-1.0, 0.0)  # sweep left: goes left
    engine.process(SensorSample(hand=Hand.LEFT, timestamp_ns=600_000_000, buttons=held, gyro_dps=Vector3(150, 0, 0)))
    assert engine.state.right_stick == (1.0, 0.0)  # sweep right, still holding: goes right
    engine.process(SensorSample(hand=Hand.LEFT, timestamp_ns=900_000_000, buttons=held, gyro_dps=Vector3(-150, 0, 0)))
    assert engine.state.right_stick == (-1.0, 0.0)  # sweep left again, still holding: must go left again
    engine.process(SensorSample(hand=Hand.LEFT, timestamp_ns=1_000_000_000, buttons=frozenset()))
    assert engine.state.right_stick == (0.0, 0.0)  # gate released: both variants let go


def test_pure_motion_hold_stays_engaged_by_orientation_after_the_swing_velocity_stops():
    # A no-button gesture's hold must track orientation (position), not the gyro_dps swing that fired
    # it — gyro drops back to ~0 the instant the swing stops, even while the pose is still physically
    # held, so reusing the trigger's own velocity condition as the "still held" check would release
    # instantly instead of holding.
    profile = {"filtering": {"alpha": 1}, "mappings": [], "macros": [
        {"id": "sweep-left", "steps": [{"type": "right_stick", "x": -1, "y": 0}]},
    ], "gestures": [
        {"id": "sweep-left-gesture", "type": "staged", "macro": "sweep-left", "xbox_target": "right_stick_left",
            "hold_until_release": [{"controller": "right", "field": "orientation_deg", "axis": "y", "max": -15.0}],
            "stages": [{"conditions": [{"controller": "right", "field": "gyro_dps", "axis": "y", "max": -200}]}]},
    ]}
    output = NullVirtualGamepad(); engine = MappingEngine(profile, output, DiagnosticsService())
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=1, gyro_dps=Vector3(0, 0, 0), orientation_deg=Vector3(0, 0, 0)))
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=2, gyro_dps=Vector3(0, -300, 0), orientation_deg=Vector3(0, -20, 0)))
    assert engine.state.right_stick == (-1.0, 0.0)  # swing crosses the threshold: fires
    # Swing stops (gyro back near zero) but the hand is still tilted left: must stay held.
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=300_000_000, gyro_dps=Vector3(0, 0, 0), orientation_deg=Vector3(0, -90, 0)))
    assert engine.state.right_stick == (-1.0, 0.0)  # still held: orientation still displaced
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=600_000_000, gyro_dps=Vector3(0, 0, 0), orientation_deg=Vector3(0, -10, 0)))
    assert engine.state.right_stick == (0.0, 0.0)  # released back toward neutral: snaps to neutral


def test_shooting_macro_takes_priority_over_a_held_sweep_on_the_same_control():
    # Real bug report: shooting (its own independent gate, right/sr) went silent whenever a held sweep
    # or windup (left/sr) was also engaged, because the held reapply ran after the macro and immediately
    # overwrote the shot's pulse — even though the two are gated on entirely separate buttons. The fix is
    # about output-control priority, not about the gates conflicting.
    profile = {"filtering": {"alpha": 1}, "mappings": [], "macros": [
        {"id": "sweep-left", "steps": [{"type": "right_stick", "x": -1, "y": 0}]},
        {"id": "shoot", "steps": [{"type": "right_stick", "x": 0, "y": 1}, {"type": "right_stick", "x": 0, "y": 0, "delay_ms": 100}]},
    ], "gestures": [
        {"id": "sweep-left-gesture", "type": "staged", "macro": "sweep-left", "xbox_target": "right_stick_left",
            "hold_until_release": {"controller": "left", "button": "sr"}, "stages": [
                {"conditions": [{"controller": "left", "button_pressed": "sr"}]},
                {"conditions": [{"controller": "left", "field": "gyro_dps", "axis": "x", "max": -100, "buttons_held": ["sr"]}]}]},
        {"id": "shoot-gesture", "type": "staged", "macro": "shoot", "xbox_target": "right_stick_up", "stages": [
            {"conditions": [{"controller": "right", "button_pressed": "sr"}]}]},
    ]}
    output = NullVirtualGamepad(); engine = MappingEngine(profile, output, DiagnosticsService())
    held = frozenset({"sr"})
    engine.process(SensorSample(hand=Hand.LEFT, timestamp_ns=1))
    engine.process(SensorSample(hand=Hand.LEFT, timestamp_ns=2, buttons=held))
    engine.process(SensorSample(hand=Hand.LEFT, timestamp_ns=300_000_000, buttons=held, gyro_dps=Vector3(-150, 0, 0)))
    assert engine.state.right_stick == (-1.0, 0.0)  # dangling left, held
    engine.process(SensorSample(hand=Hand.RIGHT, timestamp_ns=310_000_000, buttons=frozenset({"sr"})))  # shoot, still holding the sweep
    assert engine.state.right_stick == (0.0, 1.0)  # the shot must actually show, not be stomped back to (-1, 0)
    engine.process(SensorSample(hand=Hand.LEFT, timestamp_ns=320_000_000, buttons=held, gyro_dps=Vector3(-150, 0, 0)))
    assert engine.state.right_stick == (0.0, 1.0)  # still mid-pulse: held sweep must not resume early either
    engine.process(SensorSample(hand=Hand.LEFT, timestamp_ns=420_000_000, buttons=held, gyro_dps=Vector3(-150, 0, 0)))
    assert engine.state.right_stick == (-1.0, 0.0)  # pulse finished (100ms later): held sweep resumes automatically
def test_rig_combines_separate_wheel_and_pedals_into_controller_sample():
    wheel = RawRigDevice("wheel", "Test Wheel", (16384,), (True, False))
    pedals = RawRigDevice("pedals", "Test Pedals", (-32768, 32767), ())
    config = {"enabled": True, "axes": {
        "left_x": {"device": "wheel", "axis": 0, "deadzone": 0},
        "right_trigger": {"device": "pedals", "axis": 0, "released": 32767, "pressed": -32768, "deadzone": 0},
        "left_trigger": {"device": "pedals", "axis": 1, "released": 32767, "pressed": -32768}},
        "buttons": [{"device": "wheel", "button": 0, "target": "a"}]}
    sample = combine_rig([wheel, pedals], config, 42)
    assert sample.hand == Hand.CONTROLLER and sample.sequence == 42
    assert .49 < sample.stick_x < .51
    assert sample.trigger_right == 1 and sample.trigger_left == 0
    assert sample.buttons == frozenset({"a"})


def test_rig_auto_config_recognizes_typical_device_names():
    devices = [RawRigDevice("w", "Acme Racing Wheel Base", (0,), (False,) * 4),
               RawRigDevice("p", "Acme Pedals", (32767, 32767, 32767), ())]
    config = auto_rig_config(devices)
    assert config["enabled"]
    assert config["axes"]["left_x"]["device"] == "w"
    assert config["axes"]["right_trigger"]["device"] == "p"
    assert config["axes"]["left_trigger"]["device"] == "p"


def test_controller_pedals_release_after_a_full_press():
    profile = {"calibration": {}, "filtering": {}, "dead_zones": {}, "mappings": [], "gestures": [], "macros": []}
    engine = MappingEngine(profile, NullVirtualGamepad(), DiagnosticsService())
    engine.process(SensorSample(hand=Hand.CONTROLLER, timestamp_ns=1, trigger_left=1, trigger_right=1))
    assert engine.state.left_trigger == 1 and engine.state.right_trigger == 1
    engine.process(SensorSample(hand=Hand.CONTROLLER, timestamp_ns=2, trigger_left=0, trigger_right=0))
    assert engine.state.left_trigger == 0 and engine.state.right_trigger == 0


def _gyro_steering_profile(**overrides):
    steering = {"enabled": True, "controller": "primary", "toggle_button": "capture", "hold_ms": 500,
        "axis": "z", "invert": False, "full_lock_deg": 45, "deadzone_deg": 3,
        "response_curve": 1.35, "smoothing": 0}
    steering.update(overrides)
    return {"calibration": {}, "filtering": {"alpha": 1}, "mappings": [], "gestures": [], "macros": [],
        "gyro_steering": steering}


def test_primary_pad_passthrough_uses_xbox_physical_positions_and_all_analog_controls():
    output = NullVirtualGamepad(); engine = MappingEngine(_gyro_steering_profile(), output, DiagnosticsService())
    engine.process(SensorSample(hand=Hand.PRIMARY, timestamp_ns=1,
        buttons=frozenset({"b", "a", "y", "x", "lb", "rb", "minus", "plus", "ls", "rs",
            "dpad_up", "dpad_left"}),
        stick_x=.2, stick_y=-.3, stick2_x=.4, stick2_y=-.5, trigger_left=.6, trigger_right=.7))
    assert output.last_state.buttons == {"a", "b", "x", "y", "lb", "rb", "back", "start", "ls", "rs",
        "dpad_up", "dpad_left"}
    assert output.last_state.left_stick == (.2, -.3)
    assert output.last_state.right_stick == (.4, -.5)
    assert output.last_state.left_trigger == .6 and output.last_state.right_trigger == .7
    assert "capture" not in output.last_state.buttons and "home" not in output.last_state.buttons


def test_capture_requires_long_press_toggles_once_and_recenters_gyro_steering():
    feedback = []; output = NullVirtualGamepad()
    engine = MappingEngine(_gyro_steering_profile(), output, DiagnosticsService(),
        steering_callback=lambda enabled, hand: feedback.append((enabled, hand)))
    capture = frozenset({"capture"})
    engine.process(SensorSample(Hand.PRIMARY, 1_000_000_000, buttons=capture,
        stick_x=.25, stick_y=.4, orientation_deg=Vector3(0, 0, 10)))
    engine.process(SensorSample(Hand.PRIMARY, 1_499_000_000, buttons=capture,
        stick_x=.25, stick_y=.4, orientation_deg=Vector3(0, 0, 20)))
    assert not engine.gyro_steering_enabled and output.last_state.left_stick == (.25, .4)
    engine.process(SensorSample(Hand.PRIMARY, 1_500_000_000, buttons=capture,
        stick_x=.25, stick_y=.4, orientation_deg=Vector3(0, 0, 20)))
    assert engine.gyro_steering_enabled and output.last_state.left_stick == (0, .4)
    engine.process(SensorSample(Hand.PRIMARY, 1_800_000_000, buttons=capture,
        stick_x=.25, stick_y=.4, orientation_deg=Vector3(0, 0, 65)))
    assert output.last_state.left_stick == (1, .4)
    assert feedback == [(True, Hand.PRIMARY)]
    engine.process(SensorSample(Hand.PRIMARY, 1_900_000_000, buttons=frozenset(), stick_x=.25, stick_y=.4))
    engine.process(SensorSample(Hand.PRIMARY, 2_000_000_000, buttons=capture, stick_x=.25, stick_y=.4))
    engine.process(SensorSample(Hand.PRIMARY, 2_500_000_000, buttons=capture, stick_x=.25, stick_y=.4))
    assert not engine.gyro_steering_enabled and output.last_state.left_stick == (.25, .4)
    assert feedback[-1] == (False, Hand.PRIMARY)


def test_gyro_steering_deadzone_curve_inversion_and_emergency_reset():
    output = NullVirtualGamepad(); engine = MappingEngine(
        _gyro_steering_profile(invert=True, response_curve=1, smoothing=0), output, DiagnosticsService())
    engine.gyro_steering_enabled = True; engine._steering_center = 10
    engine.process(SensorSample(Hand.PRIMARY, 1, stick_y=-.2, orientation_deg=Vector3(0, 0, 12)))
    assert output.last_state.left_stick == (0, -.2)
    engine.process(SensorSample(Hand.PRIMARY, 2, stick_y=-.2, orientation_deg=Vector3(0, 0, 34)))
    assert -.51 < output.last_state.left_stick[0] < -.49
    engine.emergency_reset("test")
    assert not engine.gyro_steering_enabled and engine._steering_center is None
    assert output.last_state.left_stick == (0, 0)


def test_configured_primary_toggle_button_is_consumed_from_passthrough():
    output = NullVirtualGamepad(); engine = MappingEngine(
        _gyro_steering_profile(toggle_button="plus"), output, DiagnosticsService())
    engine.process(SensorSample(Hand.PRIMARY, 1, buttons=frozenset({"plus", "minus"})))
    assert "start" not in output.last_state.buttons
    assert "back" in output.last_state.buttons


def test_artemis_ds4_touchpad_click_is_a_capture_button_alias():
    assert tuple(SdlJoyConService.PRIMARY_BUTTONS[index] for index in range(4)) == ("b", "a", "y", "x")
    assert SdlJoyConService.PRIMARY_BUTTONS[15] == "capture"
    assert SdlJoyConService.PRIMARY_BUTTONS[20] == "capture"


def test_artemis_normalized_primary_face_buttons_are_not_swapped_twice():
    for source, target in (("a", "a"), ("b", "b"), ("x", "x"), ("y", "y")):
        output = NullVirtualGamepad(); engine = MappingEngine(_gyro_steering_profile(), output, DiagnosticsService())
        engine.process(SensorSample(Hand.PRIMARY, 1, buttons=frozenset({source})))
        assert output.last_state.buttons == {target}


def test_artemis_capture_companion_minus_is_suppressed_but_real_minus_still_passes():
    output = NullVirtualGamepad(); engine = MappingEngine(_gyro_steering_profile(), output, DiagnosticsService())
    engine.process(SensorSample(Hand.PRIMARY, 1, buttons=frozenset({"capture", "minus"})))
    assert "back" not in output.last_state.buttons
    engine.process(SensorSample(Hand.PRIMARY, 2, buttons=frozenset()))
    engine.process(SensorSample(Hand.PRIMARY, 3, buttons=frozenset({"minus"})))
    assert "back" in output.last_state.buttons


def test_rig_steering_curve_applies_after_deadzone():
    wheel = RawRigDevice("wheel", "Wheel", (16384,), ())
    linear = combine_rig([wheel], {"axes": {"left_x": {"device": "wheel", "axis": 0, "deadzone": 0, "curve": 1}}})
    soft = combine_rig([wheel], {"axes": {"left_x": {"device": "wheel", "axis": 0, "deadzone": 0, "curve": 2}}})
    assert .49 < linear.stick_x < .51
    assert .24 < soft.stick_x < .26


def _rig_pad(key="gamepad:XB1", buttons=(), hat=0, axes=(0, 0, 0, 0, 0, 0)):
    from joymoco.rig import GAMEPAD_RIG_BUTTONS
    return RawRigDevice(key, "Xbox Wireless Controller", tuple(axes),
        tuple(name in buttons for name in GAMEPAD_RIG_BUTTONS), (hat,))


def test_generic_xbox_rig_profile_merges_wheel_and_handheld_pad():
    # The shipped generic profile must forward every button, D-pad direction, both sticks and both triggers
    # from whichever Xbox pad is connected (gamepad:*) while the wheel and pedals keep their own bindings.
    import json
    from pathlib import Path
    from joymoco.rig import GAMEPAD_RIG_BUTTONS
    config = json.loads((Path(__file__).resolve().parents[1] / "profiles" / "generic xbox rig.json").read_text(encoding="utf-8-sig"))["rig"]
    wheel = RawRigDevice("joystick:Logitech G29 Driving Force Racing Wheel", "G29", (0, 0, 0, 0), (False,) * 4)
    pedals = RawRigDevice("joystick:Thrustmaster Sim Pedals", "Pedals", (-32768, -32768, -32768), ())
    for name in GAMEPAD_RIG_BUTTONS:
        assert combine_rig([wheel, pedals, _rig_pad(buttons=(name,))], config).buttons == frozenset({name})
    assert combine_rig([wheel, pedals, _rig_pad(hat=1 | 2)], config).buttons == frozenset({"dpad_up", "dpad_right"})
    assert combine_rig([wheel, pedals, _rig_pad(hat=4 | 8)], config).buttons == frozenset({"dpad_down", "dpad_left"})
    walking = combine_rig([wheel, pedals, _rig_pad(axes=(32767, -32768, 32767, 32767, 32767, 32767))], config)
    assert (walking.stick_x, walking.stick_y) == (1.0, -1.0) and (walking.stick2_x, walking.stick2_y) == (1.0, 1.0)
    assert (walking.trigger_left, walking.trigger_right) == (1.0, 1.0)
    # Pad idle, wheel turned + throttle floored: the pad's neutral must not erase the rig's movement.
    driving = combine_rig([RawRigDevice(wheel.key, "G29", (-32768, 0, 0, 0), (False,) * 4),
                           RawRigDevice(pedals.key, "Pedals", (32767, -32768, -32768), ()), _rig_pad()], config)
    assert driving.stick_x == -1.0 and driving.trigger_right == 1.0 and driving.trigger_left == 0.0
    # Pad alone (rig unplugged) still walks: nothing in the profile hard-requires the wheel.
    assert combine_rig([_rig_pad(axes=(0, 32767, 0, 0, 0, 0))], config).stick_y == 1.0


def test_shared_rig_axis_takes_the_larger_deflection_from_either_source():
    config = {"enabled": True, "axes": {"left_x": [
        {"device": "joystick:wheel", "axis": 0, "deadzone": 0},
        {"device": "gamepad:*", "axis": 0, "deadzone": 0}]}}
    wheel = lambda raw: RawRigDevice("joystick:wheel", "wheel", (raw,), ())
    assert combine_rig([wheel(16384), _rig_pad(axes=(-32768, 0, 0, 0, 0, 0))], config).stick_x == -1.0
    assert combine_rig([wheel(-32768), _rig_pad(axes=(8000, 0, 0, 0, 0, 0))], config).stick_x == -1.0
    assert combine_rig([wheel(0), _rig_pad()], config).stick_x == 0.0
    # A single dict is still accepted, and a missing device on one entry just contributes nothing.
    single = {"enabled": True, "axes": {"left_x": {"device": "gamepad:*", "axis": 0, "deadzone": 0}}}
    assert combine_rig([_rig_pad(axes=(32767, 0, 0, 0, 0, 0))], single).stick_x == 1.0
    assert combine_rig([wheel(32767)], single).stick_x == 0.0


def test_read_rig_gamepad_uses_the_fixed_layout_and_flips_y_up():
    class FakeSdl:
        def __init__(self): self.pressed = {SdlJoyConService.GAMEPAD_BUTTON_INDEX[n] for n in ("lb", "back", "dpad_down", "dpad_left")}
        def SDL_GetGamepadButton(self, pad, index): return index in self.pressed
        def SDL_GetGamepadAxis(self, pad, axis):
            return {SdlJoyConService.AXIS_LEFT_Y: -32768, SdlJoyConService.AXIS_RIGHT_X: 1000,
                    SdlJoyConService.AXIS_RIGHT_TRIGGER: 32767}.get(axis, 0)
    service = object.__new__(SdlJoyConService)
    service._sdl = FakeSdl(); service.rig_catalog = {"gamepad:XB1": {"name": "Xbox Wireless Controller"}}
    device = service._read_rig_gamepad("gamepad:XB1", pad=object())
    from joymoco.rig import GAMEPAD_RIG_AXES, GAMEPAD_RIG_BUTTONS
    assert dict(zip(GAMEPAD_RIG_AXES, device.axes)) == {"left_x": 0, "left_y": 32767, "right_x": 1000, "right_y": 0,
                                                        "left_trigger": 0, "right_trigger": 32767}
    assert {n for n, held in zip(GAMEPAD_RIG_BUTTONS, device.buttons) if held} == {"lb", "back"}
    assert device.hats == (4 | 8,)


def test_stick_curve_softens_small_pushes_keeps_direction_and_full_rim():
    from joymoco.engine import MappingEngine
    curved = {"deadzone": 0.1, "curve": 2.0}
    x, y = MappingEngine._stick_value(0.0, 0.55, curved)
    assert x == 0.0 and abs(y - 0.25) < 1e-9                  # (0.45/0.9)^2
    x, y = MappingEngine._stick_value(0.6, 0.8, curved)
    assert abs(x - 0.6) < 1e-9 and abs(y - 0.8) < 1e-9         # full deflection stays full, same direction
    assert abs(MappingEngine._stick_value(0.0, 0.55, {"deadzone": 0.1})[1] - 0.5) < 1e-9  # no curve = linear as before
