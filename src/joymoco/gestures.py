from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from .model import Hand, SensorSample


class GesturePhase(StrEnum):
    IDLE = "idle"
    PREPARED = "prepared"
    RELEASE_DETECTED = "release_detected"
    COOLDOWN = "cooldown"
    NEAR_MISS = "near_miss"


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
        self._peak_progress = 0.0
        self._peak_reason = ""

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
        cooldown_ready = sample.timestamp_ns - self.last_fire_ns >= cooldown_ns
        if passed and not self.active and required.issubset(sample.buttons) and cooldown_ready:
            self.active = True
            self.last_fire_ns = sample.timestamp_ns
            self._peak_progress, self._peak_reason = 0.0, ""
            return GestureEvent(self.definition["id"], sample.timestamp_ns, GesturePhase.RELEASE_DETECTED, f"axis={value:.1f}, threshold={threshold:.1f}")
        # Track how close swings get so a practice session's exported log shows near-misses, not just successful fires.
        progress = value / threshold if threshold else 1.0
        if progress > self._peak_progress:
            self._peak_progress = progress
            self._peak_reason = ("required button not held" if passed and not required.issubset(sample.buttons)
                else "cooldown active" if passed and not cooldown_ready else "motion below threshold")
        elif progress < .2 and self._peak_progress >= .35:
            peak, reason = self._peak_progress, self._peak_reason
            self._peak_progress, self._peak_reason = 0.0, ""
            return GestureEvent(self.definition["id"], sample.timestamp_ns, GesturePhase.NEAR_MISS, f"reached {peak * 100:.0f}% of threshold ({reason})")
        return None


class StagedGesture:
    def __init__(self, definition: dict) -> None:
        self.definition = definition
        self.stage_index = 0
        self.stage_since_ns = 0
        self.cooldown_until_ns = 0
        self._previous_buttons: dict[Hand, frozenset[str]] = {}
        self._peak_progress = 0.0
        self._peak_reason = ""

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
            self._peak_progress, self._peak_reason = 0.0, ""
            return GestureEvent(self.definition["id"], now, GesturePhase.IDLE, f"stage {stage.get('name', self.stage_index)} timed out")
        pressed = {hand: sample.buttons - self._previous_buttons.get(hand, frozenset()) for hand, sample in samples.items()}
        self._previous_buttons.update({hand: sample.buttons for hand, sample in samples.items()})
        conditions = stage.get("conditions", [])
        failures = [reason for condition in conditions if (reason := self._failure(condition, samples, pressed))]
        if failures:
            return self._track_near_miss(stage, conditions, samples, pressed, now)
        completed_name = stage.get("name", f"stage-{self.stage_index + 1}")
        self.stage_index += 1
        self.stage_since_ns = now
        self._peak_progress, self._peak_reason = 0.0, ""
        if self.stage_index < len(stages):
            return GestureEvent(self.definition["id"], now, GesturePhase.PREPARED, f"completed {completed_name}; awaiting {stages[self.stage_index].get('name', 'next stage')}")
        self.stage_index = 0
        self.cooldown_until_ns = now + int(float(self.definition.get("cooldown_ms", 250)) * 1_000_000)
        return GestureEvent(self.definition["id"], now, GesturePhase.RELEASE_DETECTED, f"completed {completed_name}")

    def _track_near_miss(self, stage: dict, conditions: list[dict], samples: dict[Hand, SensorSample],
            pressed: dict[Hand, set[str]], now: int) -> GestureEvent | None:
        # The bottleneck condition (lowest progress) is the one worth reporting back to the player.
        progress, blocking = min(((self._progress(condition, samples, pressed), condition) for condition in conditions), key=lambda item: item[0])
        if progress > self._peak_progress:
            self._peak_progress, self._peak_reason = progress, self._describe(blocking)
            return None
        if progress < .2 and self._peak_progress >= .35:
            peak, reason = self._peak_progress, self._peak_reason
            self._peak_progress, self._peak_reason = 0.0, ""
            return GestureEvent(self.definition["id"], now, GesturePhase.NEAR_MISS,
                f"near miss on {stage.get('name', 'stage')}: reached {peak * 100:.0f}% ({reason})")
        return None

    @staticmethod
    def _progress(condition: dict, samples: dict[Hand, SensorSample], pressed: dict[Hand, set[str]]) -> float:
        sample = samples.get(Hand(condition["controller"]))
        if sample is None:
            return 0.0
        if "button_pressed" in condition:
            return 1.0 if condition["button_pressed"] in pressed.get(sample.hand, set()) else 0.0
        required = set(condition.get("buttons_held", []))
        if required and not required.issubset(sample.buttons):
            return 0.0
        minimum, maximum = condition.get("min"), condition.get("max")
        if minimum is None and maximum is None:
            return 1.0
        field = condition.get("field", "gyro_dps")
        source = getattr(sample, field)
        value = source.axis(condition.get("axis", "x")) if hasattr(source, "axis") else source
        threshold = minimum if minimum is not None else maximum
        return value / threshold if threshold else 1.0

    @staticmethod
    def _describe(condition: dict) -> str:
        if "button_pressed" in condition:
            return f"button {condition['button_pressed']} press"
        required = condition.get("buttons_held")
        minimum, maximum = condition.get("min"), condition.get("max")
        if minimum is None and maximum is None and required:
            return f"buttons {'+'.join(required)} held"
        field, axis = condition.get("field", "gyro_dps"), condition.get("axis", "x")
        threshold = minimum if minimum is not None else maximum
        return f"{condition.get('controller')} {field} {axis} target {threshold}"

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
