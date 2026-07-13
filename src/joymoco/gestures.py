from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from .model import Hand, SensorSample


class GesturePhase(StrEnum):
    IDLE = "idle"
    PREPARED = "prepared"
    RELEASE_DETECTED = "release_detected"
    COOLDOWN = "cooldown"


@dataclass(slots=True)
class GestureEvent:
    gesture_id: str
    timestamp_ns: int
    phase: GesturePhase
    reason: str


class ThresholdGesture:
    def __init__(self, definition: dict) -> None:
        self.definition = definition
        self.active = False
        self.last_fire_ns = 0

    def update(self, samples: dict[Hand, SensorSample]) -> GestureEvent | None:
        hand = Hand(self.definition["controller"])
        sample = samples.get(hand)
        if not sample:
            return None
        source = getattr(sample, self.definition.get("source", "gyro_dps"))
        value = source.axis(self.definition.get("axis", "x"))
        threshold = float(self.definition.get("threshold", 100.0))
        hysteresis = float(self.definition.get("hysteresis", 15.0))
        cooldown_ns = int(float(self.definition.get("cooldown_ms", 250)) * 1_000_000)
        required = set(self.definition.get("required_buttons", []))
        passed = value >= threshold if threshold >= 0 else value <= threshold
        released = value < threshold - hysteresis if threshold >= 0 else value > threshold + hysteresis
        if released:
            self.active = False
        if passed and not self.active and required.issubset(sample.buttons) and sample.timestamp_ns - self.last_fire_ns >= cooldown_ns:
            self.active = True
            self.last_fire_ns = sample.timestamp_ns
            return GestureEvent(self.definition["id"], sample.timestamp_ns, GesturePhase.RELEASE_DETECTED, f"axis={value:.1f}, threshold={threshold:.1f}")
        return None


class StagedGesture:
    def __init__(self, definition: dict) -> None:
        self.definition = definition
        self.stage_index = 0
        self.stage_since_ns = 0
        self.cooldown_until_ns = 0
        self._previous_buttons: dict[Hand, frozenset[str]] = {}

    def update(self, samples: dict[Hand, SensorSample]) -> GestureEvent | None:
        if not samples:
            return None
        now = max(sample.timestamp_ns for sample in samples.values())
        if now < self.cooldown_until_ns:
            return None
        stages = self.definition.get("stages", [])
        if not stages:
            return None
        stage = stages[self.stage_index]
        timeout_ns = int(float(stage.get("timeout_ms", 0)) * 1_000_000)
        if self.stage_index and timeout_ns and now - self.stage_since_ns > timeout_ns:
            self.stage_index = 0
            return GestureEvent(self.definition["id"], now, GesturePhase.IDLE, f"stage {stage.get('name', self.stage_index)} timed out")
        pressed = {hand: sample.buttons - self._previous_buttons.get(hand, frozenset()) for hand, sample in samples.items()}
        self._previous_buttons.update({hand: sample.buttons for hand, sample in samples.items()})
        failures = [reason for condition in stage.get("conditions", []) if (reason := self._failure(condition, samples, pressed))]
        if failures:
            return None
        completed_name = stage.get("name", f"stage-{self.stage_index + 1}")
        self.stage_index += 1
        self.stage_since_ns = now
        if self.stage_index < len(stages):
            return GestureEvent(self.definition["id"], now, GesturePhase.PREPARED, f"completed {completed_name}; awaiting {stages[self.stage_index].get('name', 'next stage')}")
        self.stage_index = 0
        self.cooldown_until_ns = now + int(float(self.definition.get("cooldown_ms", 250)) * 1_000_000)
        return GestureEvent(self.definition["id"], now, GesturePhase.RELEASE_DETECTED, f"completed {completed_name}")

    @staticmethod
    def _failure(condition: dict, samples: dict[Hand, SensorSample], pressed: dict[Hand, set[str]]) -> str | None:
        sample = samples.get(Hand(condition["controller"]))
        if sample is None:
            return "controller unavailable"
        if condition.get("button_pressed") not in (None, *pressed.get(sample.hand, set())):
            return "button press not detected"
        if "button_pressed" in condition:
            return None
        required = set(condition.get("buttons_held", []))
        if not required.issubset(sample.buttons):
            return "required buttons not held"
        field = condition.get("field", "gyro_dps")
        source = getattr(sample, field)
        value = source.axis(condition.get("axis", "x")) if hasattr(source, "axis") else source
        minimum, maximum = condition.get("min"), condition.get("max")
        if minimum is not None and value < float(minimum): return f"{field} below minimum"
        if maximum is not None and value > float(maximum): return f"{field} above maximum"
        return None
