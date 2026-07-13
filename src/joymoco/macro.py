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

    def start(self, macro: dict, now_ns: int) -> int:
        run_id = next(self._ids)
        due = now_ns
        for index, action in enumerate(macro.get("steps", [])):
            due += int(action.get("delay_ms", 0) * 1_000_000)
            heappush(self._queue, ScheduledStep(due, index, run_id, action))
        return run_id

    def cancel(self, run_id: int) -> None:
        self._cancelled.add(run_id)
        self.state.reset()

    def cancel_all(self) -> None:
        self._queue.clear()
        self._cancelled.clear()
        self.state.reset()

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
