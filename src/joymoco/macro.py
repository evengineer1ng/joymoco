from __future__ import annotations

from dataclasses import dataclass
from heapq import heappop, heappush
from itertools import count

from .model import VirtualState


@dataclass(order=True, slots=True)
class ScheduledStep:
    due_ns: int
    order: int
    run_id: int
    action: dict


class MacroRunner:
    def __init__(self, state: VirtualState) -> None:
        self.state = state
        self._queue: list[ScheduledStep] = []
        self._ids = count(1)
        self._cancelled: set[int] = set()

    def start(self, macro: dict, now_ns: int, power: float = 1.0) -> int:
        run_id = next(self._ids)
        due = now_ns
        for index, action in enumerate(macro.get("steps", [])):
            due += int(self._delay_ms(action, power) * 1_000_000)
            heappush(self._queue, ScheduledStep(due, index, run_id, action))
        return run_id

    @staticmethod
    def _delay_ms(action: dict, power: float) -> float:
        # A power-scaled step (e.g. a shot's charge-and-release hold) interpolates its hold duration
        # between a floor and cap off the triggering gesture's 0..1 magnitude instead of a fixed delay.
        scaled = action.get("power_delay_ms")
        if not scaled: return action.get("delay_ms", 0)
        low, high = float(scaled.get("min", 0)), float(scaled.get("max", 0))
        return low + (high - low) * max(0.0, min(1.0, power))

    def cancel(self, run_id: int) -> None:
        self._cancelled.add(run_id)
        self.state.reset()

    def cancel_all(self) -> None:
        self._queue.clear()
        self._cancelled.clear()
        self.state.reset()

    def active_controls(self) -> set[str]:
        # Controls a still-running macro hasn't finished writing to yet — e.g. a shot's pulse has a
        # pending "snap back to neutral" step queued ~100ms out even after its first step already fired.
        # A continuous output (a held sweep, a stick passthrough) should yield to whichever control this
        # names for as long as it's active, then resume automatically the instant the macro finishes.
        return {step.action["type"] for step in self._queue
            if step.run_id not in self._cancelled and step.action.get("type") in
                {"left_stick", "right_stick", "left_trigger", "right_trigger"}}

    def tick(self, now_ns: int) -> bool:
        changed = False
        while self._queue and self._queue[0].due_ns <= now_ns:
            step = heappop(self._queue)
            if step.run_id not in self._cancelled:
                self._apply(step.action)
                changed = True
        return changed

    def _apply(self, action: dict) -> None:
        kind = action["type"]
        if kind == "button_press": self.state.buttons.add(action["button"])
        elif kind == "button_release": self.state.buttons.discard(action["button"])
        elif kind in {"left_stick", "right_stick"}: setattr(self.state, kind, (float(action.get("x", 0)), float(action.get("y", 0))))
        elif kind in {"left_trigger", "right_trigger"}: setattr(self.state, kind, float(action.get("value", 0)))
        elif kind == "reset": self.state.reset()
