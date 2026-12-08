from __future__ import annotations

import math
from threading import RLock
from time import perf_counter_ns

from .calibration import Calibration, SensorCalibrationService, SensorFilterPipeline
from .diagnostics import DiagnosticsService
from .gestures import GesturePhase, StagedGesture, ThresholdGesture, gate_open, hold_open
from .gyro_aim import (GyroAimState, HandTrack, combine_hands, gyro_hands, gyro_rate_fraction, hand_settings,
    ASSUMED_HALF_FOV_DEG, setting as aim_setting, pitch_value as aim_pitch_value, stick_rate, to_game_stick, track_rates, update_track)
from .headlook import HeadLookPublisher
from .imu_wheel import WheelHand, WheelState, setting as wheel_setting, steering_value, update_hand
from .imu_walk import LegTrack, WalkState, combine as walk_combine, engage as walk_engage, setting as walk_setting, update_leg
from .macro import MacroRunner
from .model import Hand, SensorSample, Vector3, VirtualState
from .output import VirtualGamepadService
from .input_merge import merge_rig_state
from .pointer import PointerMode, MouseOutput


CONTROLLER_BUTTONS = ("a", "b", "x", "y", "lb", "rb", "back", "start", "home", "ls", "rs",
    "dpad_up", "dpad_down", "dpad_left", "dpad_right")
PRIMARY_BUTTON_MAP = {
    # Artemis/Apollo's DS4 stream has already normalized the Switch face-button positions to the
    # conventional Xbox/DS4 layout. Preserve those logical names instead of swapping them twice.
    "a": "a", "b": "b", "x": "x", "y": "y",
    "lb": "lb", "rb": "rb", "minus": "back", "plus": "start", "home": "home",
    "ls": "ls", "rs": "rs", "dpad_up": "dpad_up", "dpad_down": "dpad_down",
    "dpad_left": "dpad_left", "dpad_right": "dpad_right",
}

_DIAG = 0.70710678
# up_left/up_right lean mostly horizontal (20° above the x-axis) rather than a full 45° diagonal: enough
# vertical component to read as "up-ish" and stay distinct from plain left/right, but not enough to cross
# a game's own "flick the stick up = shoot" threshold, since plain "up" is deliberately not a pose here.
_UP_X, _UP_Y = 0.93969, 0.34202
POSE_VECTORS = {
    "left": (-1.0, 0.0), "right": (1.0, 0.0), "down": (0.0, -1.0),
    "up_left": (-_UP_X, _UP_Y), "up_right": (_UP_X, _UP_Y),
    "down_left": (-_DIAG, -_DIAG), "down_right": (_DIAG, -_DIAG),
}
# For a held (not one-shot) stick-direction xbox_target, e.g. winding up a slapshot and keeping it
# wound until release rather than an instant pulse-and-return.
STICK_HOLD_VECTORS = {
    "up": (0.0, 1.0), "down": (0.0, -1.0), "left": (-1.0, 0.0), "right": (1.0, 0.0),
    "up_left": (-_DIAG, _DIAG), "up_right": (_DIAG, _DIAG),
    "down_left": (-_DIAG, -_DIAG), "down_right": (_DIAG, -_DIAG),
}


class MappingEngine:
    def __init__(self, profile: dict, output: VirtualGamepadService, diagnostics: DiagnosticsService, gesture_callback=None,
                 mouse_output: MouseOutput | None = None, steering_callback=None) -> None:
        self.profile, self.output, self.diagnostics = profile, output, diagnostics
        self.state, self.samples = VirtualState(), {}
        self._merge_rig = profile.get("rig", {}).get("merge_with_joycons", False)
        self._rig_sample = None
        self._pose_state: dict[str, dict] = {}
        # gyro_aim: per-mapping runtime state, the latest calibrated-but-unfiltered sample per hand (gyro_aim
        # does its own small-motion-only smoothing; the global EMA would only add lag to flicks), and an
        # optional right-stick override the GUI uses to probe the game's dead zone / full-stick turn speed.
        self.aim_states: dict[str, GyroAimState] = {}
        self._unfiltered: dict[Hand, SensorSample] = {}
        self._aim_toggle: dict[str, dict] = {}
        self.aim_probe: tuple[float, float] | None = None
        # imu_wheel: per-mapping runtime, and whether any Joy-Con wheel is steering right now (driving context).
        self.wheel_states: dict[str, WheelState] = {}
        self.wheel_active = False
        # imu_walk: pocket Joy-Cons walking you around while the walk button is held.
        self.walk_states: dict[str, WalkState] = {}
        self.aim_toggle_callback = None
        self.pointer = PointerMode(profile.get("pointer_mode", {}), mouse_output)
        self.calibration, self.filters = SensorCalibrationService(), SensorFilterPipeline(profile.get("filtering", {}).get("alpha", .42))
        for hand in Hand:
            saved = profile.get("calibration", {}).get(hand.value, {})
            gyro, neutral = saved.get("gyro_bias", {}), saved.get("neutral_orientation", {})
            self.calibration.values[hand] = Calibration(
                Vector3(float(gyro.get("x", 0)), float(gyro.get("y", 0)), float(gyro.get("z", 0))),
                Vector3(float(neutral.get("x", 0)), float(neutral.get("y", 0)), float(neutral.get("z", 0))),
            )
        self.macros = MacroRunner(self.state)
        # Independent of VirtualState/output below: an optional local head-
        # look offset in the NHL mod's pancake first-person camera, published
        # from a spare physical stick untouched by gesture/macro output.
        self.head_look = HeadLookPublisher.from_profile(profile.get("head_look", {}))
        self.held_variants: dict[str, dict] = {}
        self.layers = {"default"}
        self.lock = RLock()
        self.gesture_callback = gesture_callback
        self.steering_callback = steering_callback
        self.gyro_steering_enabled = False
        self._steering_center: float | None = None
        self._steering_output = 0.0
        self._steering_hold_started_ns: int | None = None
        self._steering_toggle_fired = False
        self.gestures = []
        for definition in profile.get("gestures", []):
            if not definition.get("enabled", True):
                continue
            self.gestures.append(StagedGesture(definition) if definition.get("type") == "staged" else ThresholdGesture(definition))

    def process(self, raw: SensorSample) -> None:
        started = perf_counter_ns()
        with self.lock:
            if self._merge_rig and raw.hand == Hand.CONTROLLER:
                self._rig_sample = raw if raw.connected else None
                if self.aim_probe is not None: self.state.right_stick = self.aim_probe
                self.output.apply(merge_rig_state(self.state, self._rig_sample))
                return
            # Published at JoyMoCo's normal per-device poll rate, straight from
            # the raw pre-filter/pre-gesture sample, so Skill Stick logic below
            # can never affect it (and disconnect naturally sends neutral).
            self.head_look.publish(raw)
            if not raw.connected:
                self.samples.pop(raw.hand, None)
                self.pointer.samples.pop(raw.hand, None)
                self.emergency_reset(f"{raw.hand.value} Joy-Con disconnected")
                return
            calibrated = self.calibration.apply(raw)
            self._unfiltered[raw.hand] = calibrated
            sample = self.filters.apply(calibrated)
            self.pointer.update(sample)
            # Rebuild from Pointer Mode's raw cache so bindings on another controller are consumed on
            # activation and restored on release immediately, without waiting for that device's next poll.
            self.samples = {hand: self.pointer.mask(cached, self.pointer.consumed_for(cached))
                for hand, cached in self.pointer.samples.items()}
            sample = self.samples[sample.hand]
            controller = self.samples.get(Hand.CONTROLLER)
            controller = controller if controller and controller.connected else None
            primary = self.samples.get(Hand.PRIMARY)
            primary = primary if primary and primary.connected else None
            try: steering_hand = Hand(self.profile.get("gyro_steering", {}).get("controller", "primary"))
            except ValueError: steering_hand = Hand.PRIMARY
            steering_sample = self.samples.get(steering_hand)
            steering_sample = steering_sample if steering_sample and steering_sample.connected else None
            self._update_steering_toggle(sample)
            for gesture_id, definition in list(self.held_variants.items()):
                release = definition.get("hold_until_release", {})
                if not hold_open(release, self.samples):
                    self._apply_held_output(definition, False); self.held_variants.pop(gesture_id, None)
                    self.diagnostics.record("hold_released", {"gesture": gesture_id, "source": release,
                        "reason": "hold condition no longer satisfied"})
            self._apply_button_mappings()
            if controller:
                for button in CONTROLLER_BUTTONS:
                    (self.state.buttons.add if button in controller.buttons else self.state.buttons.discard)(button)
            if primary:
                steering_config = self.profile.get("gyro_steering", {})
                consumed = steering_config.get("toggle_button", "capture") if (
                    steering_config.get("enabled", False) and steering_hand == Hand.PRIMARY) else None
                consumed_sources = {consumed} if consumed else set()
                # Artemis/Apollo's DS4 bridge can report the Switch Capture press as both touchpad-click
                # (our capture alias) and Back/Minus in the same report. Suppress that companion only
                # while Capture is actually present; a real standalone Minus press still reaches Back.
                if consumed == "capture" and "capture" in primary.buttons:
                    consumed_sources.add("minus")
                for source_button, target_button in PRIMARY_BUTTON_MAP.items():
                    (self.state.buttons.add if source_button in primary.buttons and source_button not in consumed_sources
                     else self.state.buttons.discard)(target_button)
            for detector in self.gestures:
                event = detector.update(self.samples)
                if event:
                    self.diagnostics.record("gesture", event)
                    if event.phase == GesturePhase.RELEASE_DETECTED:
                        if self.gesture_callback: self.gesture_callback(detector.definition, event)
                        hold = detector.definition.get("hold_until_release")
                        if hold and hold_open(hold, self.samples):
                            gesture_id = detector.definition["id"]
                            # Pop-then-reinsert moves this id to the end of the dict, so when several
                            # direction variants share the same gate button and all stay registered while
                            # held, iteration order (and therefore last-write-wins in the apply loop
                            # below) reflects whichever one fired *most recently*, not just first.
                            self.held_variants.pop(gesture_id, None)
                            self.held_variants[gesture_id] = detector.definition
                            self._apply_held_output(detector.definition, True)
                            self.diagnostics.record("hold_engaged", {"gesture": detector.definition["id"], "source": hold})
                        else:
                            macro_id = detector.definition.get("macro")
                            macro = next((m for m in self.profile.get("macros", []) if m["id"] == macro_id), None)
                            if macro: self.macros.start(macro, event.timestamp_ns, event.magnitude)
            self.macros.tick(sample.timestamp_ns)
            # A macro still mid-flight (e.g. a shot's pulse-then-neutral-reset pair) owns whichever
            # control it names until it finishes — otherwise a held sweep/windup that also targets that
            # control would silently overwrite the shot's value the instant it fires, even though the two
            # are gated on entirely separate buttons. This is purely about output-control priority, not
            # about the gates conflicting.
            protected_controls = self.macros.active_controls()
            for definition in self.held_variants.values():
                control = self._held_output_control(definition.get("xbox_target", ""))
                if control in protected_controls: continue
                self._apply_held_output(definition, True)
            # A plain gamepad's sticks/triggers pass straight through with no profile authoring required;
            # reapply after macros for the same reason physical stick mappings are reapplied below.
            if controller:
                if "left_stick" not in protected_controls: self.state.left_stick = (controller.stick_x, controller.stick_y)
                if "right_stick" not in protected_controls: self.state.right_stick = (controller.stick2_x, controller.stick2_y)
                # Passthrough is authoritative for this tick. Using max(previous, current) latched a pedal
                # forever after the first full press (or a transient full-scale value during USB startup).
                # Continuous gyro mappings are reapplied immediately below and can still override it.
                if "left_trigger" not in protected_controls: self.state.left_trigger = controller.trigger_left
                if "right_trigger" not in protected_controls: self.state.right_trigger = controller.trigger_right
            if primary:
                if "left_stick" not in protected_controls:
                    self.state.left_stick = (primary.stick_x, primary.stick_y)
                if "right_stick" not in protected_controls:
                    self.state.right_stick = (primary.stick2_x, primary.stick2_y)
                if "left_trigger" not in protected_controls: self.state.left_trigger = primary.trigger_left
                if "right_trigger" not in protected_controls: self.state.right_trigger = primary.trigger_right
            # Sticks and gyro-analog outputs (including a gated ramp like sprint) are continuous controls.
            # Reapply their latest samples after macros so a held direction/ramp cannot be neutralized by
            # a macro step, by the controller passthrough above, or by an update arriving from another hand.
            for mapping in self.profile.get("mappings", []):
                source = mapping.get("source", {})
                if source.get("type") not in {"stick", "gyro_analog", "pose_stick", "gyro_aim"}: continue
                if mapping.get("output", {}).get("control") in protected_controls: continue
                if source.get("type") == "gyro_aim":
                    self._apply_gyro_aim(mapping); continue
                try: source_hand = Hand(source.get("controller"))
                except ValueError: continue
                cached = self.samples.get(source_hand)
                if cached: self._direct(mapping, cached)
            # Walk mode adds to the left stick (the plain stick keeps working on top of it).
            for mapping in self.profile.get("mappings", []):
                if mapping.get("source", {}).get("type") == "imu_walk" and "left_stick" not in protected_controls:
                    self._apply_walk(mapping, has_plain=bool(controller or primary or any(
                        m.get("enabled", True) and m.get("source", {}).get("type") in {"stick", "pose_stick"}
                        and m.get("output", {}).get("control") == "left_stick" for m in self.profile.get("mappings", []))))
            # Joy-Con wheels go last among stick writers: while held, the wheel owns left-stick X.
            self.wheel_active = False
            for mapping in self.profile.get("mappings", []):
                if mapping.get("source", {}).get("type") == "imu_wheel" and "left_stick" not in protected_controls:
                    self.wheel_active |= self._apply_wheel(mapping)
            if steering_sample and self.gyro_steering_enabled and "left_stick" not in protected_controls:
                self.state.left_stick = (self._steering_value(steering_sample), self.state.left_stick[1])
            if self.aim_probe is not None: self.state.right_stick = self.aim_probe
            self.output.apply(merge_rig_state(self.state, self._rig_sample) if self._merge_rig else self.state)
            self.diagnostics.processing_latency_ms = (perf_counter_ns() - raw.timestamp_ns) / 1_000_000

    def _direct(self, mapping: dict, sample: SensorSample) -> None:
        if not mapping.get("enabled", True) or mapping.get("layer", "default") not in self.layers: return
        source = mapping["source"]
        if source.get("controller") != sample.hand.value: return
        target = mapping["output"]
        if source["type"] == "stick":
            x, y = (sample.stick2_x, sample.stick2_y) if source.get("stick", "left") == "right" else (sample.stick_x, sample.stick_y)
            value = self._stick_value(x, y, source)
            setattr(self.state, target["control"], value)
        elif source["type"] == "button":
            button = target["button"]
            (self.state.buttons.add if source["button"] in sample.buttons else self.state.buttons.discard)(button)
        elif source["type"] == "gyro_analog":
            gate = source.get("gate")
            if gate and not self._gate_open(gate): return
            field = getattr(sample, source.get("field", "gyro_dps"))
            raw = field.axis(source.get("axis", "x")) if hasattr(field, "axis") else field
            control = target["control"]
            if control in {"left_trigger", "right_trigger"}:
                scaled = source.get("scale", .005) * raw
                base, ceiling = float(source.get("base", 0.0)), float(source.get("max", 1.0))
                if "peak" in source:
                    # Two-point calibration from a recorded min/max hustle: floor is the sensor
                    # magnitude that still counts as "no real effort," peak is full effort.
                    floor, peak = float(source.get("floor", 0.0)), float(source["peak"])
                    span = peak - floor
                    magnitude = max(0.0, min(1.0, (abs(raw) - floor) / span)) if span else 0.0
                else:
                    magnitude = max(0.0, min(1.0, abs(scaled)))
                setattr(self.state, control, max(0.0, min(1.0, base + (ceiling - base) * magnitude)))
            else:
                scaled = source.get("scale", .005) * raw
                current = list(getattr(self.state, control))
                current[0 if target.get("axis", "x") == "x" else 1] = max(-1.0, min(1.0, scaled))
                setattr(self.state, control, tuple(current))
        elif source["type"] == "pose_stick":
            # A "dangle stick": hold the gate button and whichever recorded pose (left/right/up_left/
            # up_right/down/down_left/down_right) the current tilt is closest to — measured relative to
            # wherever the controller was pointed the instant the gate was first pressed, not a fixed
            # calibration-time center — becomes the stick's output. Releasing the gate disengages
            # instantly (stick snaps to neutral) and the next press recenters fresh from scratch.
            control = target["control"]
            gate = source.get("gate")
            state = self._pose_state.setdefault(mapping["id"], {"held": False, "center": None})
            if not (gate and self._gate_open(gate)):
                if state["held"]:
                    # Falling edge: disengage exactly once. After this the mapping is a true no-op, so
                    # whatever else wants right_stick (physical stick passthrough, a real controller's
                    # own stick, a discrete gesture) can drive it again without being stomped back to
                    # zero on every subsequent tick just because the gate happens to still be closed.
                    state["held"] = False; state["center"] = None
                    setattr(self.state, control, (0.0, 0.0))
                return
            field = getattr(sample, source.get("field", "orientation_deg"))
            axes = source.get("axes", ["x", "y"])
            h_raw, v_raw = field.axis(axes[0]), field.axis(axes[1])
            anchor = source.get("anchor")
            if anchor:
                # Subtract a second hand's orientation on the same axes before anything else sees the
                # value, so a shared rotation both hands pick up together (torso/body turning while
                # skating) cancels out and only the hands' motion *relative to each other* drives the
                # pose. This does not cancel independent per-sensor gyro drift (each Joy-Con's own bias
                # is uncorrelated with the other's) — only rotation the two hands genuinely share.
                try: anchor_hand = Hand(anchor.get("controller"))
                except ValueError: anchor_hand = None
                anchor_sample = self.samples.get(anchor_hand) if anchor_hand else None
                if anchor_sample:
                    anchor_field = getattr(anchor_sample, anchor.get("field", source.get("field", "orientation_deg")))
                    h_raw -= anchor_field.axis(axes[0]); v_raw -= anchor_field.axis(axes[1])
            if not state["held"]:
                state["held"] = True; state["center"] = (h_raw, v_raw)
            center_h, center_v = state["center"]
            delta_h, delta_v = h_raw - center_h, v_raw - center_v
            candidates = {"neutral": (0.0, 0.0)}
            candidates.update(source.get("poses", {}))
            # neutral_bias > 1 shrinks neutral's *effective* distance, so a pose has to be genuinely
            # closer — not just closer than dead-center — before it wins. Plain nearest-neighbor (bias
            # 1.0) puts the neutral/pose boundary at the halfway point to every pose, which reads as
            # "way too eager" to leave center for the slightest tilt.
            neutral_bias = max(0.1, float(source.get("neutral_bias", 1.0)))
            def _distance(name: str) -> float:
                px, py = candidates[name]
                raw = ((delta_h - px) ** 2 + (delta_v - py) ** 2) ** 0.5
                return raw / neutral_bias if name == "neutral" else raw
            best = min(candidates, key=_distance)
            value = (0.0, 0.0) if best == "neutral" else POSE_VECTORS.get(best, (0.0, 0.0))
            rotation = source.get("rotation", "normal")
            vx, vy = value
            if rotation == "clockwise": vx, vy = vy, -vx
            elif rotation == "counterclockwise": vx, vy = -vy, vx
            elif rotation == "180": vx, vy = -vx, -vy
            setattr(self.state, control, (vx, vy))

    def _gate_open(self, gate: dict) -> bool:
        return gate_open(gate, self.samples)

    TRIGGER_TARGETS = {"left_trigger", "right_trigger"}

    def _apply_button_mappings(self) -> None:
        """All `button` mappings at once, OR-ed per output across every connected hand's latest sample.

        Evaluating them one mapping and one incoming sample at a time let a second binding of the same Xbox
        button release it while the first was still held (e.g. right A and right SR both -> A: A alone read as
        not pressed), and two hands binding one output flickered at the poll rate. An output may also be
        `left_trigger`/`right_trigger` (full pull while held), for Joy-Con ZL/ZR which have no analog travel.
        """
        held: dict[str, bool] = {}
        for mapping in self.profile.get("mappings", []):
            source = mapping.get("source", {})
            if source.get("type") != "button": continue
            if not mapping.get("enabled", True) or mapping.get("layer", "default") not in self.layers: continue
            output = mapping.get("output", {})
            target = output.get("button") or output.get("control")
            if not target: continue
            try: cached = self.samples.get(Hand(source.get("controller")))
            except ValueError: cached = None
            down = bool(cached and cached.connected and source.get("button") in cached.buttons)
            held[target] = held.get(target, False) or down
        for target, down in held.items():
            if target in self.TRIGGER_TARGETS: setattr(self.state, target, 1.0 if down else 0.0)
            else: (self.state.buttons.add if down else self.state.buttons.discard)(target)

    def _apply_wheel(self, mapping: dict) -> bool:
        """Hold the gate: the calibrated wheel angle drives Xbox left-stick X. Returns whether it's steering."""
        if not mapping.get("enabled", True) or mapping.get("layer", "default") not in self.layers: return False
        source = mapping["source"]
        state = self.wheel_states.setdefault(mapping["id"], WheelState())
        hands = source.get("hands", {})
        gate = source.get("gate")
        engaged = bool(hands and gate and self._gate_open(gate))
        if not engaged:
            if state.active: state.hands.clear()  # next engage starts fresh from the gravity angle
            state.active, state.output = False, 0.0
            return False
        blend = max(0.0, min(1.0, float(wheel_setting(source, "gravity_blend"))))
        angles = []
        for hand, config in hands.items():
            try: sample = self._unfiltered.get(Hand(hand))
            except ValueError: sample = None
            if not (sample and sample.connected): continue
            track = state.hands.setdefault(hand, WheelHand())
            update_hand(sample, config, track, blend)
            if track.angle is not None: angles.append(track.angle * float(config.get("scale", 1.0)))
        if not angles: return False
        state.active = True
        state.angle = sum(angles) / len(angles)
        state.output = steering_value(state.angle, source)
        self.state.left_stick = (state.output, self.state.left_stick[1])
        return True

    def _apply_walk(self, mapping: dict, has_plain: bool) -> None:
        """Keep both legs' tracks current; while the gate is held, add the walking vector to the left stick."""
        if not mapping.get("enabled", True) or mapping.get("layer", "default") not in self.layers: return
        source = mapping["source"]
        state = self.walk_states.setdefault(mapping["id"], WalkState())
        legs = source.get("legs", {})
        gate = source.get("gate")
        engaged = bool(legs and gate and self._gate_open(gate))
        if engaged and not state.active: walk_engage(state)
        newest = None
        for leg, config in legs.items():
            try: sample = self._unfiltered.get(Hand(leg))
            except ValueError: sample = None
            if not (sample and sample.connected): state.legs.pop(leg, None); continue
            track = state.legs.setdefault(leg, LegTrack())
            update_leg(sample, config, track, source, engaged)
            newest = max(newest or 0, sample.timestamp_ns)
        if walk_setting(source, "direction") == "hand":
            try: hand = self._unfiltered.get(Hand(walk_setting(source, "heading_hand")))
            except ValueError: hand = None
            if hand and hand.connected:
                state.hand = state.hand or LegTrack()
                update_leg(hand, {"sign": float(walk_setting(source, "hand_sign"))}, state.hand, source, engaged)
        state.active = engaged and bool(state.legs)
        if not state.active:
            state.output, state.pace = (0.0, 0.0), 0.0
            return
        dt = 0.0 if state.last_ns is None or newest is None else max(0.0, min(0.05, (newest - state.last_ns) / 1e9))
        if newest is not None: state.last_ns = newest
        wx, wy = walk_combine(state, source, dt)
        bx, by = self.state.left_stick if has_plain else (0.0, 0.0)
        x, y = bx + wx, by + wy
        n = math.hypot(x, y)
        self.state.left_stick = (x / n, y / n) if n > 1.0 else (x, y)

    def _update_aim_toggle(self, mapping: dict, source: dict) -> None:
        # Optional in-hand toggle: hold `gyro_toggle.button` for `hold_ms` to flip gyro_enabled (stick aim stays).
        toggle = source.get("gyro_toggle")
        if not toggle: return
        state = self._aim_toggle.setdefault(mapping["id"], {"since": None, "fired": False})
        try: cached = self.samples.get(Hand(toggle.get("controller")))
        except ValueError: cached = None
        if not (cached and toggle.get("button") in cached.buttons):
            state["since"], state["fired"] = None, False; return
        if state["since"] is None: state["since"] = cached.timestamp_ns; return
        if state["fired"] or cached.timestamp_ns - state["since"] < int(toggle.get("hold_ms", 600)) * 1_000_000: return
        state["fired"] = True
        source["gyro_enabled"] = not aim_setting(source, "gyro_enabled")
        self.diagnostics.record("gyro_aim_toggle", {"mapping": mapping["id"], "gyro_enabled": source["gyro_enabled"]})
        if self.aim_toggle_callback: self.aim_toggle_callback(source["gyro_enabled"])

    def _apply_gyro_aim(self, mapping: dict) -> None:
        if not mapping.get("enabled", True) or mapping.get("layer", "default") not in self.layers: return
        source = mapping["source"]
        control = mapping.get("output", {}).get("control", "right_stick")
        state = self.aim_states.setdefault(mapping["id"], GyroAimState())
        self._update_aim_toggle(mapping, source)
        rx = ry = 0.0
        stick = source.get("stick")
        if stick:
            try: stick_sample = self.samples.get(Hand(stick.get("controller")))
            except ValueError: stick_sample = None
            if stick_sample and stick_sample.connected:
                x, y = ((stick_sample.stick2_x, stick_sample.stick2_y) if stick.get("stick", "left") == "right"
                        else (stick_sample.stick_x, stick_sample.stick_y))
                rotation = stick.get("rotation", "normal")
                if rotation == "clockwise": x, y = y, -x
                elif rotation == "counterclockwise": x, y = -y, x
                elif rotation == "180": x, y = -x, -y
                rx, ry = stick_rate(x, y, {**source, "stick_deadzone": stick.get("deadzone", aim_setting(source, "stick_deadzone"))})
        stick_rx, stick_ry = rx, ry
        samples = {}
        for name in gyro_hands(source):
            try: cached = self._unfiltered.get(Hand(name))
            except ValueError: cached = None
            if cached and cached.connected: samples[name] = cached
        primary = gyro_hands(source)[0]
        gate = source.get("gate")
        # While a Joy-Con wheel steers (driving), ZL is the brake: never let it swing the camera with the wheel.
        active = bool(aim_setting(source, "gyro_enabled") and primary in samples and not self.wheel_active
                      and (not gate or self._gate_open(gate)))
        fresh_primary = False
        for name, cached in samples.items():
            # The engine ticks on every hand's sample; fold each *new* gyro reading in exactly once.
            track = state.hands.setdefault(name, HandTrack())
            if cached.timestamp_ns == track.last_ts: continue
            track.last_ts = cached.timestamp_ns
            update_track(cached, source, track, learn_bias=not active)
            fresh_primary |= name == primary
        if fresh_primary:
            # Smoothing advances once per primary-hand reading, so a second hand doesn't double its speed.
            used = [h for h in gyro_hands(source) if h in samples]
            rates = [track_rates(state.hands[h], hand_settings(source, h)) for h in used]
            if active:
                (yaw, pitch), state.two_handed = combine_hands(rates, source)
                state.last_rates = (yaw, pitch)
                state.fraction = gyro_rate_fraction(yaw, pitch, source, state)
            else:
                state.fraction, state.ema, state.two_handed = (0.0, 0.0), (0.0, 0.0), False
                state.last_rates = rates[0]
        if active:
            gx, gy = state.fraction
            rx, ry = rx + gx, ry + gy
        state.gyro_active = active
        output = aim_setting(source, "output")
        if output in {"mouse_desktop", "mouse_game"}:
            # Dual aim: another gyro_aim drives this stick for the game, so this one is a mouse only while its own
            # gate is held. It leaves the stick alone and clicks only while held (ZR must not click into the game).
            shared = self._stick_aim_shares(mapping, control)
            if fresh_primary and (active or not shared):  # released: hands off the cursor (your real mouse works)
                self._aim_mouse(source, state, (stick_rx, stick_ry), samples[primary].timestamp_ns, output)
            elif shared and not active: state.mouse_ns = None  # no stale time step when you pick it up again
            self._aim_clicks(source, state, not shared or not gate or self._gate_open(gate))
            state.last_output = (0.0, 0.0)  # the virtual pad's right stick stays neutral while the mouse aims
            if shared: return
        else:
            self._aim_clicks(source, state, False)
            state.mouse_ns = state.mouse_pos = state.mouse_set = None
            state.last_output = to_game_stick(rx, ry, source)
        setattr(self.state, control, state.last_output)

    def _stick_aim_shares(self, mapping: dict, control: str) -> bool:
        """True if another enabled, active-layer gyro_aim drives `control` as a stick (mouse + stick dual aim)."""
        return any(other is not mapping and other.get("enabled", True) and other.get("layer", "default") in self.layers
                   and other.get("source", {}).get("type") == "gyro_aim"
                   and aim_setting(other["source"], "output") not in {"mouse_desktop", "mouse_game"}
                   and other.get("output", {}).get("control", "right_stick") == control
                   for other in self.profile.get("mappings", []))

    def _aim_mouse(self, source: dict, state: GyroAimState, stick: tuple[float, float], now_ns: int, output: str) -> None:
        """Move the Windows cursor from the same aim pipeline: gyro by degrees, the stick at a fixed speed.

        Gyro: camera °/s (the rate fraction × full_stick_dps = hand °/s × sensitivity) × pixels per degree, where the
        default pixels/degree puts the cursor at the screen edge when you point at the screen edge (with a calibrated
        sensitivity). Desktop mode places the cursor exactly; game mode sends relative moves for PC games.
        """
        mouse = self.pointer.output
        dt = 0.0 if state.mouse_ns is None else max(0.0, min(0.05, (now_ns - state.mouse_ns) / 1e9))
        state.mouse_ns = now_ns
        config = source.get("mouse", {})
        width = (mouse.screen_size() if hasattr(mouse, "screen_size") else (1920, 1080))[0]
        px_per_deg = float(config.get("px_per_deg") or (width / 2) / ASSUMED_HALF_FOV_DEG)
        stick_px_s = float(config.get("stick_px_s", 1500.0))
        gx, gy = state.fraction if state.gyro_active else (0.0, 0.0)
        full = max(1.0, float(aim_setting(source, "full_stick_dps")))
        full_pitch = max(1.0, aim_pitch_value(source, "full_stick_dps"))  # undoes the fraction's own pitch scale
        dx = (gx * full * px_per_deg + stick[0] * stick_px_s) * dt
        dy = -(gy * full_pitch * px_per_deg + stick[1] * stick_px_s) * dt  # screen y grows downward
        if output == "mouse_desktop" and hasattr(mouse, "move_to"):
            actual = mouse.position()
            if state.mouse_pos is None or actual != state.mouse_set:
                state.mouse_pos = (float(actual[0]), float(actual[1]))  # the real mouse moved it: carry on from there
            x, y = state.mouse_pos[0] + dx, state.mouse_pos[1] + dy
            state.mouse_pos = (x, y)
            target = (round(x), round(y))
            if target != state.mouse_set or state.mouse_set is None:
                # Like a laser pointer: aiming past the screen edge parks the cursor at the edge but keeps the
                # virtual position, so coming back lands where you point instead of shifting the whole frame.
                mouse.move_to(*target)
                state.mouse_set = mouse.position()
        else:
            rx, ry = state.mouse_rem[0] + dx, state.mouse_rem[1] + dy
            ix, iy = round(rx), round(ry)
            if ix or iy: mouse.move(ix, iy)
            state.mouse_rem = (rx - ix, ry - iy)

    def _aim_clicks(self, source: dict, state: GyroAimState, enabled: bool) -> None:
        defaults = {"left": {"controller": "right", "button": "zr"}, "right": {"controller": "right", "button": "shoulder"}}
        bindings = source.get("mouse", {}).get("clicks", defaults)
        for name in ("left", "right"):
            binding = bindings.get(name) or {}
            try: cached = self.samples.get(Hand(binding.get("controller")))
            except ValueError: cached = None
            down = bool(enabled and cached and binding.get("button") in cached.buttons)
            if down != state.clicks.get(name, False):
                self.pointer.output.button(name, down); state.clicks[name] = down

    def _update_steering_toggle(self, sample: SensorSample) -> None:
        config = self.profile.get("gyro_steering", {})
        if not config.get("enabled", False) or sample.hand.value != config.get("controller", "primary"):
            return
        hotkey = str(config.get("toggle_button", "capture"))
        if hotkey not in sample.buttons:
            self._steering_hold_started_ns = None
            self._steering_toggle_fired = False
            return
        if self._steering_hold_started_ns is None:
            self._steering_hold_started_ns = sample.timestamp_ns
            return
        hold_ns = max(100, int(config.get("hold_ms", 500))) * 1_000_000
        if self._steering_toggle_fired or sample.timestamp_ns - self._steering_hold_started_ns < hold_ns:
            return
        self._steering_toggle_fired = True
        self.gyro_steering_enabled = not self.gyro_steering_enabled
        self._steering_output = 0.0
        self._steering_center = self._steering_axis(sample) if self.gyro_steering_enabled else None
        self.diagnostics.record("gyro_steering", {"enabled": self.gyro_steering_enabled,
            "controller": sample.hand.value, "center": self._steering_center})
        if self.steering_callback: self.steering_callback(self.gyro_steering_enabled, sample.hand)

    def _steering_axis(self, sample: SensorSample) -> float:
        axis = str(self.profile.get("gyro_steering", {}).get("axis", "z"))
        return sample.orientation_deg.axis(axis if axis in {"x", "y", "z"} else "z")

    def _steering_value(self, sample: SensorSample) -> float:
        config = self.profile.get("gyro_steering", {})
        current = self._steering_axis(sample)
        if self._steering_center is None: self._steering_center = current
        delta = current - self._steering_center
        if config.get("invert", False): delta = -delta
        full_lock = max(1.0, float(config.get("full_lock_deg", 45.0)))
        deadzone = max(0.0, min(full_lock - .01, float(config.get("deadzone_deg", 3.0))))
        magnitude = abs(delta)
        normalized = 0.0 if magnitude <= deadzone else min(1.0, (magnitude - deadzone) / (full_lock - deadzone))
        curve = max(.1, float(config.get("response_curve", 1.35)))
        target = math.copysign(normalized ** curve, delta) if normalized else 0.0
        smoothing = max(0.0, min(.95, float(config.get("smoothing", .25))))
        self._steering_output = self._steering_output * smoothing + target * (1.0 - smoothing)
        return max(-1.0, min(1.0, self._steering_output))

    @staticmethod
    def _held_output_control(target: str) -> str | None:
        # Which VirtualState field a held xbox_target actually writes to, so the engine can tell whether
        # it collides with a control an in-flight macro (e.g. a shot) currently owns. Plain buttons never
        # collide with a macro this way since macro button steps target a specific named button, not a
        # shared continuous control.
        if target in {"left_trigger", "right_trigger"}: return target
        if target.startswith("left_stick_") or target.startswith("right_stick_"):
            return target.split("_stick_", 1)[0] + "_stick"
        return None

    def _apply_held_output(self, definition: dict, active: bool) -> None:
        target = definition.get("xbox_target", "")
        buttons = {"a", "b", "x", "y", "lb", "rb", "back", "start", "home", "ls", "rs",
            "dpad_up", "dpad_down", "dpad_left", "dpad_right"}
        if target in buttons:
            (self.state.buttons.add if active else self.state.buttons.discard)(target); return
        if target in {"left_trigger", "right_trigger"}:
            setattr(self.state, target, 1.0 if active else 0.0); return
        if target.endswith("_hold") and target.removesuffix("_hold") in {"a", "b", "x", "y"}:
            button = target.removesuffix("_hold")
            (self.state.buttons.add if active else self.state.buttons.discard)(button); return
        parts = target.split("_")
        if len(parts) == 2 and parts[0] in {"lt", "rt", "lb", "rb"} and parts[1] in {"a", "b", "x", "y", "lt", "rt"}:
            for part in parts:
                if part in {"lt", "rt"}: setattr(self.state, "left_trigger" if part == "lt" else "right_trigger", 1.0 if active else 0.0)
                else: (self.state.buttons.add if active else self.state.buttons.discard)(part)
            return
        if target.startswith("left_stick_") or target.startswith("right_stick_"):
            control, direction = target.split("_stick_", 1)
            vector = STICK_HOLD_VECTORS.get(direction)
            if vector is not None: setattr(self.state, f"{control}_stick", vector if active else (0.0, 0.0))

    @staticmethod
    def _stick_value(x: float, y: float, source: dict) -> tuple[float, float]:
        rotation = source.get("rotation", "normal")
        if rotation == "clockwise": x, y = y, -x
        elif rotation == "counterclockwise": x, y = -y, x
        elif rotation == "180": x, y = -x, -y
        deadzone = max(0.0, min(.95, float(source.get("deadzone", .10))))
        magnitude = min(1.0, math.hypot(x, y))
        if magnitude <= deadzone: return (0.0, 0.0)
        # Radial rescaling removes center drift without turning the remaining travel into a digital threshold.
        scaled = (magnitude - deadzone) / (1.0 - deadzone)
        # Optional radial response curve (>1 = gentler small pushes, still full at the rim, direction kept):
        # a Joy-Con stick's short throw otherwise reaches big deflections from tiny thumb movements.
        scaled **= max(0.1, min(5.0, float(source.get("curve", 1.0))))
        factor = scaled / magnitude
        return (max(-1.0, min(1.0, x * factor)), max(-1.0, min(1.0, y * factor)))

    def emergency_reset(self, reason: str) -> None:
        with self.lock:
            self.held_variants.clear(); self.macros.cancel_all(); self.output.emergency_reset()
            self.pointer.reset()
            self._rig_sample = None
            self.state.reset(); self._pose_state.clear()
            # Keep each gyro_aim's learned bias/gravity; drop anything that could carry motion across the reset.
            self.aim_probe = None; self._aim_toggle.clear(); self._unfiltered.clear()
            self.wheel_states.clear(); self.wheel_active = False; self.walk_states.clear()
            for aim in self.aim_states.values():
                for name, down in aim.clicks.items():
                    if down: self.pointer.output.button(name, False)
                aim.clicks.clear(); aim.mouse_ns = aim.mouse_pos = aim.mouse_set = None
                aim.ema = aim.fraction = aim.last_output = (0.0, 0.0); aim.gyro_active = False
            self.gyro_steering_enabled = False; self._steering_center = None; self._steering_output = 0.0
            self._steering_hold_started_ns = None; self._steering_toggle_fired = False
            self.diagnostics.record("emergency_reset", {"reason": reason})

    def calibration_payload(self) -> dict:
        def vector(value: Vector3) -> dict: return {"x": value.x, "y": value.y, "z": value.z}
        return {hand.value: {"gyro_bias": vector(value.gyro_bias), "neutral_orientation": vector(value.neutral_orientation)} for hand, value in self.calibration.values.items()}

    def recenter(self) -> None:
        for hand, sample in self.samples.items():
            previous = self.calibration.values[hand].neutral_orientation
            self.calibration.values[hand].neutral_orientation = Vector3(
                previous.x + sample.orientation_deg.x,
                previous.y + sample.orientation_deg.y,
                previous.z + sample.orientation_deg.z,
            )
        self.filters = SensorFilterPipeline(self.profile.get("filtering", {}).get("alpha", .42))
        self.diagnostics.record("calibration", {"action": "recenter"})
