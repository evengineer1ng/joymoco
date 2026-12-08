from __future__ import annotations

import queue
import threading
from time import sleep
from dataclasses import dataclass

from .diagnostics import DiagnosticsService
from .devices import JoyConDeviceService
from .model import Hand


@dataclass(frozen=True, slots=True)
class RumbleCommand:
    source: str
    levels: dict[Hand, float]
    duration_ms: int
    gap_after_ms: int = 0
    wait_for_completion: bool = False


class RumbleBridge:
    """Serializes haptics off the input and ViGEm callback threads."""
    SIDE_HANDS = {"left": (Hand.LEFT,), "right": (Hand.RIGHT,), "both": (Hand.LEFT, Hand.RIGHT),
        "left_leg": (Hand.LEFT_LEG,), "right_leg": (Hand.RIGHT_LEG,), "controller": (Hand.CONTROLLER,),
        "primary": (Hand.PRIMARY,)}

    def __init__(self, devices: JoyConDeviceService, settings: dict, diagnostics: DiagnosticsService) -> None:
        self.devices, self.settings, self.diagnostics = devices, settings, diagnostics
        self._queue: queue.Queue[RumbleCommand | None] = queue.Queue(maxsize=64)
        self._thread = threading.Thread(target=self._loop, name="joycon-haptics", daemon=True)
        self._thread.start()

    def game_rumble(self, large_motor: int, small_motor: int) -> None:
        if not self.settings.get("game_generated", True): return
        self._enqueue(RumbleCommand("game", {Hand.LEFT: large_motor / 255, Hand.RIGHT: small_motor / 255}, 120))

    def mapper_pulse(self, hand: Hand | None = None, intensity: float = .35, duration_ms: int = 45, cue: bool = False) -> None:
        # cue=True: a Take Lab step cue you're meant to follow; in-game mapper feedback being off doesn't silence it.
        if not cue and not self.settings.get("mapper_feedback", True): return
        hands = (Hand.LEFT, Hand.RIGHT) if hand is None else (hand,)
        self._enqueue(RumbleCommand("mapper", {h: intensity for h in hands}, duration_ms))

    def play_effect(self, effect: dict) -> None:
        if effect.get("steps"):
            default_side = effect.get("side", "both")
            for step in effect["steps"]:
                side = step.get("side", default_side); intensity = max(0.0, min(1.0, float(step.get("intensity", .4))))
                hands = self._hands_for(side)
                self._enqueue(RumbleCommand("mapper", {h: intensity for h in hands},
                    max(10, int(step.get("duration_ms", 40))), max(0, int(step.get("gap_ms", 0))), True))
            return
        side = effect.get("side", "both"); intensity = max(0.0, min(1.0, float(effect.get("intensity", .4))))
        hands = self._hands_for(side)
        pulses = max(1, min(10, int(effect.get("pulses", 1)))); duration = max(10, int(effect.get("duration_ms", 45))); gap = max(0, int(effect.get("gap_ms", 35)))
        for index in range(pulses):
            self._enqueue(RumbleCommand("mapper", {h: intensity for h in hands}, duration, gap if index < pulses - 1 else 0, True))

    def _hands_for(self, side: str) -> tuple[Hand, ...]:
        # "left+right_leg" style multi-selection: union each "+"-joined token's hands, deduped, in order.
        seen: list[Hand] = []
        for token in str(side).split("+"):
            for hand in self.SIDE_HANDS.get(token.strip(), ()):
                if hand not in seen: seen.append(hand)
        return tuple(seen)

    def _enqueue(self, command: RumbleCommand) -> None:
        if not self.settings.get("enabled", True): return
        try: self._queue.put_nowait(command)
        except queue.Full: self.diagnostics.record("rumble_warning", {"reason": "haptic queue full", "source": command.source})

    def _loop(self) -> None:
        while True:
            command = self._queue.get()
            if command is None: return
            scale = max(0.0, min(1.0, float(self.settings.get("scale", 1))))
            try:
                for hand, level in command.levels.items():
                    self.devices.rumble(hand, level * scale, level * scale, command.duration_ms)
                self.diagnostics.record("rumble", command)
                if command.wait_for_completion or command.gap_after_ms: sleep((command.duration_ms + command.gap_after_ms) / 1000)
            except Exception as exc:
                self.diagnostics.record("rumble_warning", {"reason": str(exc), "source": command.source})

    def close(self) -> None:
        try: self._queue.put_nowait(None)
        except queue.Full:
            try: self._queue.get_nowait(); self._queue.put_nowait(None)
            except queue.Empty: pass
        self._thread.join(timeout=1)
