from __future__ import annotations

import math
import sys
from dataclasses import replace
from typing import Protocol

from .model import Hand, SensorSample


class MouseOutput(Protocol):
    def move(self, dx: int, dy: int) -> None: ...
    def button(self, name: str, pressed: bool) -> None: ...


class NullMouseOutput:
    def move(self, dx: int, dy: int) -> None: pass
    def button(self, name: str, pressed: bool) -> None: pass
    def position(self) -> tuple[int, int]: return (0, 0)
    def move_to(self, x: int, y: int) -> None: pass
    def screen_size(self) -> tuple[int, int]: return (1920, 1080)


class WindowsMouseOutput:
    """Small SendInput adapter. Relative moves never reposition/warp the cursor."""
    def __init__(self) -> None:
        if sys.platform != "win32": raise OSError("Windows mouse output is only available on Windows")
        import ctypes
        self._ctypes = ctypes

    def _send(self, flags: int, dx: int = 0, dy: int = 0) -> None:
        c = self._ctypes
        class MOUSEINPUT(c.Structure):
            _fields_ = [("dx", c.c_long), ("dy", c.c_long), ("mouseData", c.c_ulong),
                ("dwFlags", c.c_ulong), ("time", c.c_ulong), ("dwExtraInfo", c.POINTER(c.c_ulong))]
        class INPUTUNION(c.Union): _fields_ = [("mi", MOUSEINPUT)]
        class INPUT(c.Structure): _fields_ = [("type", c.c_ulong), ("union", INPUTUNION)]
        event = INPUT(0, INPUTUNION(mi=MOUSEINPUT(dx, dy, 0, flags, 0, None)))
        if c.windll.user32.SendInput(1, c.byref(event), c.sizeof(event)) != 1:
            raise c.WinError()

    def move(self, dx: int, dy: int) -> None:
        if dx or dy: self._send(0x0001, dx, dy)

    def position(self) -> tuple[int, int]:
        point = (self._ctypes.c_long * 2)()
        self._ctypes.windll.user32.GetCursorPos(point)
        return point[0], point[1]

    def move_to(self, x: int, y: int) -> None:
        """Place the cursor exactly (desktop test): unlike relative SendInput, unaffected by pointer acceleration."""
        self._ctypes.windll.user32.SetCursorPos(int(x), int(y))

    def screen_size(self) -> tuple[int, int]:
        user32 = self._ctypes.windll.user32
        return user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)

    def button(self, name: str, pressed: bool) -> None:
        flags = {("left", True): 0x0002, ("left", False): 0x0004,
                 ("right", True): 0x0008, ("right", False): 0x0010}
        self._send(flags[(name, pressed)])


class PointerMode:
    """Profile-scoped, button-gated relative orientation pointer overlay."""
    def __init__(self, config: dict, output: MouseOutput | None = None) -> None:
        self.config = config
        if output is None:
            try: output = WindowsMouseOutput()
            except OSError: output = NullMouseOutput()
        self.output = output
        self.samples: dict[Hand, SensorSample] = {}
        self.active = False
        self.center: tuple[float, float] | None = None
        self.filtered = (0.0, 0.0)
        self.emitted = (0.0, 0.0)
        self.last_ns = 0
        self.clicks = {"left": False, "right": False}

    @staticmethod
    def _binding(config: dict, name: str) -> tuple[Hand, str] | None:
        value = config.get("bindings", {}).get(name, {})
        try: return Hand(value["controller"]), str(value["button"])
        except (KeyError, ValueError, TypeError): return None

    def _down(self, binding: tuple[Hand, str] | None) -> bool:
        return bool(binding and binding[1] in self.samples.get(binding[0], SensorSample(binding[0])).buttons)

    def update(self, sample: SensorSample) -> set[str]:
        self.samples[sample.hand] = sample
        if not self.config.get("enabled", False):
            self.reset(); return set()
        hold = self._binding(self.config, "hold")
        held = self._down(hold)
        if held and not self.active:
            owner = self.samples.get(hold[0]) if hold else None
            if owner:
                axes = self.config.get("axes", ["z", "y"])
                self.center = (owner.orientation_deg.axis(axes[0]), owner.orientation_deg.axis(axes[1]))
                self.filtered = self.emitted = (0.0, 0.0)
                self.last_ns = sample.timestamp_ns
                self.active = True
        elif not held and self.active:
            self.reset()
        if not self.active or not hold: return set()

        owner = self.samples.get(hold[0])
        if owner and self.center:
            axes = self.config.get("axes", ["z", "y"])
            dx = owner.orientation_deg.axis(axes[0]) - self.center[0]
            dy = owner.orientation_deg.axis(axes[1]) - self.center[1]
            deadzone = max(0.0, float(self.config.get("deadzone_deg", 0.75)))
            magnitude = math.hypot(dx, dy)
            if magnitude <= deadzone: dx = dy = 0.0
            elif magnitude: dx *= (magnitude - deadzone) / magnitude; dy *= (magnitude - deadzone) / magnitude
            curve = max(0.1, float(self.config.get("response_curve", 1.0)))
            dx = math.copysign(abs(dx) ** curve, dx) * float(self.config.get("sensitivity_x", 20.0))
            dy = math.copysign(abs(dy) ** curve, dy) * float(self.config.get("sensitivity_y", 20.0))
            if self.config.get("invert_x", False): dx = -dx
            if self.config.get("invert_y", False): dy = -dy
            smoothing = max(0.0, min(0.95, float(self.config.get("smoothing", 0.25))))
            target = (self.filtered[0] * smoothing + dx * (1 - smoothing),
                      self.filtered[1] * smoothing + dy * (1 - smoothing))
            dt = max(0.001, (sample.timestamp_ns - self.last_ns) / 1_000_000_000) if self.last_ns else 0.001
            cap = max(1.0, float(self.config.get("max_velocity", 2200.0))) * dt
            mx = max(-cap, min(cap, target[0] - self.emitted[0]))
            my = max(-cap, min(cap, target[1] - self.emitted[1]))
            ix, iy = round(mx), round(my)
            self.output.move(ix, iy)
            self.filtered = target
            self.emitted = (self.emitted[0] + ix, self.emitted[1] + iy)
            self.last_ns = sample.timestamp_ns

        consumed = {hold[1]} if sample.hand == hold[0] else set()
        for name in ("left", "right"):
            binding = self._binding(self.config, name)
            down = self._down(binding)
            if down != self.clicks[name]: self.output.button(name, down); self.clicks[name] = down
            if binding and sample.hand == binding[0]: consumed.add(binding[1])
        return consumed

    def consumed_for(self, sample: SensorSample) -> set[str]:
        if not self.active: return set()
        consumed = set()
        for name in ("hold", "left", "right"):
            binding = self._binding(self.config, name)
            if binding and sample.hand == binding[0]: consumed.add(binding[1])
        return consumed

    def mask(self, sample: SensorSample, consumed: set[str]) -> SensorSample:
        return replace(sample, buttons=frozenset(sample.buttons - consumed)) if consumed else sample

    def reset(self) -> None:
        for name, down in self.clicks.items():
            if down: self.output.button(name, False)
        self.clicks = {"left": False, "right": False}
        self.active = False; self.center = None; self.filtered = self.emitted = (0.0, 0.0); self.last_ns = 0
