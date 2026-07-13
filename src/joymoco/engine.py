from __future__ import annotations

import math
from threading import RLock
from time import perf_counter_ns

from .calibration import Calibration, SensorCalibrationService, SensorFilterPipeline
from .diagnostics import DiagnosticsService
from .gestures import GesturePhase, StagedGesture, ThresholdGesture
from .macro import MacroRunner
from .model import Hand, SensorSample, Vector3, VirtualState
from .output import VirtualGamepadService


class MappingEngine:
    def __init__(self, profile: dict, output: VirtualGamepadService, diagnostics: DiagnosticsService, gesture_callback=None) -> None:
        self.profile, self.output, self.diagnostics = profile, output, diagnostics
        self.state, self.samples = VirtualState(), {}
        self.calibration, self.filters = SensorCalibrationService(), SensorFilterPipeline(profile.get("filtering", {}).get("alpha", .42))
        for hand in Hand:
            saved = profile.get("calibration", {}).get(hand.value, {})
            gyro, neutral = saved.get("gyro_bias", {}), saved.get("neutral_orientation", {})
            self.calibration.values[hand] = Calibration(
                Vector3(float(gyro.get("x", 0)), float(gyro.get("y", 0)), float(gyro.get("z", 0))),
                Vector3(float(neutral.get("x", 0)), float(neutral.get("y", 0)), float(neutral.get("z", 0))),
            )
        self.macros = MacroRunner(self.state)
        self.held_variants: dict[str, dict] = {}
        self.layers = {"default"}
        self.lock = RLock()
        self.gesture_callback = gesture_callback
        self.gestures = []
        for definition in profile.get("gestures", []):
            if not definition.get("enabled", True):
                continue
            self.gestures.append(StagedGesture(definition) if definition.get("type") == "staged" else ThresholdGesture(definition))

    def process(self, raw: SensorSample) -> None:
        started = perf_counter_ns()
        with self.lock:
            if not raw.connected:
                self.samples.pop(raw.hand, None)
                self.emergency_reset(f"{raw.hand.value} Joy-Con disconnected")
                return
            sample = self.filters.apply(self.calibration.apply(raw))
            self.samples[sample.hand] = sample
            for gesture_id, definition in list(self.held_variants.items()):
                release = definition.get("hold_until_release", {})
                source = self.samples.get(Hand(release["controller"])) if release.get("controller") else None
                if source is None or release.get("button") not in source.buttons:
                    self._apply_held_output(definition, False); self.held_variants.pop(gesture_id, None)
                    self.diagnostics.record("hold_released", {"gesture": gesture_id, "source": release,
                        "reason": "controller unavailable" if source is None else "selected button reported released",
                        "observed_buttons": sorted(source.buttons) if source else [], "sequence": source.sequence if source else None})
            for mapping in self.profile.get("mappings", []):
                if mapping.get("source", {}).get("type") != "stick": self._direct(mapping, sample)
            for detector in self.gestures:
                event = detector.update(self.samples)
                if event:
                    self.diagnostics.record("gesture", event)
                    if event.phase == GesturePhase.RELEASE_DETECTED:
                        if self.gesture_callback: self.gesture_callback(detector.definition, event)
                        hold = detector.definition.get("hold_until_release")
                        held_sample = self.samples.get(Hand(hold["controller"])) if hold and hold.get("controller") else None
                        if hold and held_sample and hold.get("button") in held_sample.buttons:
                            self.held_variants[detector.definition["id"]] = detector.definition
                            self._apply_held_output(detector.definition, True)
                            self.diagnostics.record("hold_engaged", {"gesture": detector.definition["id"], "source": hold})
                        else:
                            macro_id = detector.definition.get("macro")
                            macro = next((m for m in self.profile.get("macros", []) if m["id"] == macro_id), None)
                            if macro: self.macros.start(macro, event.timestamp_ns)
            self.macros.tick(sample.timestamp_ns)
            for definition in self.held_variants.values(): self._apply_held_output(definition, True)
            # Physical sticks are continuous controls. Reapply their latest samples after macros so a held
            # direction cannot be neutralized by a macro step or by an update arriving from the other hand.
            for mapping in self.profile.get("mappings", []):
                source = mapping.get("source", {})
                if source.get("type") != "stick": continue
                try: source_hand = Hand(source.get("controller"))
                except ValueError: continue
                cached = self.samples.get(source_hand)
                if cached: self._direct(mapping, cached)
            self.output.apply(self.state)
            self.diagnostics.processing_latency_ms = (perf_counter_ns() - raw.timestamp_ns) / 1_000_000

    def _direct(self, mapping: dict, sample: SensorSample) -> None:
        if not mapping.get("enabled", True) or mapping.get("layer", "default") not in self.layers: return
        source = mapping["source"]
        if source.get("controller") != sample.hand.value: return
        target = mapping["output"]
        if source["type"] == "stick":
            value = self._stick_value(sample.stick_x, sample.stick_y, source)
            setattr(self.state, target["control"], value)
        elif source["type"] == "button":
            button = target["button"]
            (self.state.buttons.add if source["button"] in sample.buttons else self.state.buttons.discard)(button)
        elif source["type"] == "gyro_analog":
            value = source.get("scale", .005) * sample.gyro_dps.axis(source.get("axis", "x"))
            value = max(-1, min(1, value))
            current = list(getattr(self.state, target["control"]))
            current[0 if target.get("axis", "x") == "x" else 1] = value
            setattr(self.state, target["control"], tuple(current))

    def _apply_held_output(self, definition: dict, active: bool) -> None:
        target = definition.get("xbox_target", "")
        buttons = {"a", "b", "x", "y", "lb", "rb", "back", "start", "ls", "rs",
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
        factor = scaled / magnitude
        return (max(-1.0, min(1.0, x * factor)), max(-1.0, min(1.0, y * factor)))

    def emergency_reset(self, reason: str) -> None:
        with self.lock:
            self.held_variants.clear(); self.macros.cancel_all(); self.output.emergency_reset(); self.diagnostics.record("emergency_reset", {"reason": reason})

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
