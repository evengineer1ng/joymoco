from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from .model import Hand, SensorSample


def gate_open(gate: dict, samples: dict[Hand, SensorSample]) -> bool:
    # Shared by MappingEngine._gate_open (a stick/gyro_analog mapping's gate) and a gesture's
    # hold_until_release: either a held Joy-Con button ({"controller", "button"}) or a still-satisfied
    # motion threshold ({"controller", "field", "axis", "min"/"max"}) — the same shape either way, so a
    # "hold while this pose lasts" gesture with no button at all can reuse its own trigger condition.
    try: hand = Hand(gate.get("controller"))
    except ValueError: return False
    sample = samples.get(hand)
    if sample is None: return False
    if "button" in gate: return gate["button"] in sample.buttons
    field = getattr(sample, gate.get("field", "trigger_right"), None)
    if field is None: return False
    value = field.axis(gate.get("axis", "x")) if hasattr(field, "axis") else field
    minimum, maximum = gate.get("min"), gate.get("max")
    if minimum is not None and value < float(minimum): return False
    if maximum is not None and value > float(maximum): return False
    return True


def hold_open(hold: dict | list[dict], samples: dict[Hand, SensorSample]) -> bool:
    # A hold_until_release is usually a single gate dict, but a pure-motion (no button) hold needs one
    # orientation condition per hand/axis that fed the original trigger, all of which must still hold —
    # e.g. a swing that required both hands' gyro crossing a threshold needs both hands still tilted
    # before the hold releases, not just one.
    if isinstance(hold, list):
        return bool(hold) and all(gate_open(item, samples) for item in hold)
    return gate_open(hold, samples)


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
    magnitude: float = 1.0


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
            magnitude = self._magnitude(value)
            return GestureEvent(self.definition["id"], sample.timestamp_ns, GesturePhase.RELEASE_DETECTED,
                f"axis={value:.1f}, threshold={threshold:.1f}", magnitude)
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

    def _magnitude(self, value: float) -> float:
        # Optional windup calibration (e.g. a recorded soft/hard kick pair) normalizes the triggering
        # value into 0..1 so a macro step can scale its hold duration; uncalibrated gestures get 1.0.
        peak = self.definition.get("power_peak")
        if peak is None:
            return 1.0
        floor, span = float(self.definition.get("power_floor", 0.0)), float(peak) - float(self.definition.get("power_floor", 0.0))
        return max(0.0, min(1.0, (abs(value) - floor) / span)) if span else 0.0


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
        stages = self.definition.get("stages", [])
        if not stages:
            return None
        hold = self.definition.get("hold_until_release") or self._implicit_hold(stages)
        if hold and self.stage_index != 0 and not hold_open(hold, samples):
            # The gate that let us skip re-arming stage 0 (see below) is no longer open — a fresh press
            # (or, for a motion-only gate, a fresh crossing of the threshold) is required to start
            # another hold session, same as the very first time.
            self.stage_index = 0
        if now < self.cooldown_until_ns:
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
        # While the gate button is still held, skip straight back to the motion stage instead of
        # requiring a brand new press — otherwise a hold-mode gesture could only ever fire once per
        # physical hold, since stage 0 is edge-triggered on the press and that edge never repeats while
        # the button stays down (e.g. sweeping left, then right, then left again without releasing).
        self.stage_index = len(stages) - 1 if hold and len(stages) > 1 and hold_open(hold, samples) else 0
        self.cooldown_until_ns = now + int(float(self.definition.get("cooldown_ms", 250)) * 1_000_000)
        return GestureEvent(self.definition["id"], now, GesturePhase.RELEASE_DETECTED,
            f"completed {completed_name}", self._stage_magnitude(stage, samples))

    @staticmethod
    def _implicit_hold(stages: list[dict]) -> list[dict] | None:
        # Stage 0 is normally an edge-triggered button press ("press sl"). A profile author can name an
        # explicit hold_until_release, but most recorded gestures never got one (see
        # XboxInputSurface._buttons_held_throughout) even though the intent was always "this button must
        # still be down for the later stage to count" — otherwise a swing thrown seconds after a
        # long-released tap still fires. Skip the inference when a later stage is itself another
        # button_pressed edge (a multi-tap combo), since those stages are *supposed* to see the gate
        # button released and re-pressed between taps.
        if any(condition.get("button_pressed") for stage in stages[1:] for condition in stage.get("conditions", [])):
            return None
        conditions = stages[0].get("conditions", []) if stages else []
        gates = [{"controller": condition["controller"], "button": condition["button_pressed"]}
            for condition in conditions if condition.get("button_pressed")]
        return gates or None

    @staticmethod
    def _stage_magnitude(stage: dict, samples: dict[Hand, SensorSample]) -> float:
        # A condition carrying power_floor/power_peak (e.g. from a recorded soft/hard kick pair) reports
        # how hard *this* completion was, 0..1, so a macro step can scale a hold duration off it.
        magnitudes = []
        for condition in stage.get("conditions", []):
            if "power_peak" not in condition: continue
            sample = samples.get(Hand(condition["controller"])) if condition.get("controller") else None
            if sample is None: continue
            field = condition.get("field", "gyro_dps")
            source = getattr(sample, field)
            value = source.axis(condition.get("axis", "x")) if hasattr(source, "axis") else source
            floor, peak = float(condition.get("power_floor", 0.0)), float(condition["power_peak"])
            span = peak - floor
            magnitudes.append(max(0.0, min(1.0, (abs(value) - floor) / span)) if span else 0.0)
        return max(magnitudes) if magnitudes else 1.0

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
