from __future__ import annotations

from abc import ABC, abstractmethod

from .model import VirtualState


class VirtualGamepadService(ABC):
    @abstractmethod
    def apply(self, state: VirtualState) -> None: ...
    @abstractmethod
    def emergency_reset(self) -> None: ...
    @abstractmethod
    def close(self) -> None: ...


class NullVirtualGamepad(VirtualGamepadService):
    def __init__(self) -> None:
        self.last_state = VirtualState()
    def apply(self, state: VirtualState) -> None:
        self.last_state = VirtualState(set(state.buttons), state.left_stick, state.right_stick, state.left_trigger, state.right_trigger)
    def emergency_reset(self) -> None: self.last_state.reset()
    def close(self) -> None: self.emergency_reset()


class VGamepadXbox360(VirtualGamepadService):
    BUTTONS = {
        "a": "XUSB_GAMEPAD_A", "b": "XUSB_GAMEPAD_B", "x": "XUSB_GAMEPAD_X", "y": "XUSB_GAMEPAD_Y",
        "lb": "XUSB_GAMEPAD_LEFT_SHOULDER", "rb": "XUSB_GAMEPAD_RIGHT_SHOULDER",
        "back": "XUSB_GAMEPAD_BACK", "start": "XUSB_GAMEPAD_START", "ls": "XUSB_GAMEPAD_LEFT_THUMB",
        "rs": "XUSB_GAMEPAD_RIGHT_THUMB", "dpad_up": "XUSB_GAMEPAD_DPAD_UP", "dpad_down": "XUSB_GAMEPAD_DPAD_DOWN",
        "dpad_left": "XUSB_GAMEPAD_DPAD_LEFT", "dpad_right": "XUSB_GAMEPAD_DPAD_RIGHT",
    }
    def __init__(self, rumble_callback=None) -> None:
        import vgamepad as vg
        self.vg, self.pad, self.pressed = vg, vg.VX360Gamepad(), set()
        self._rumble_callback = rumble_callback
        if rumble_callback:
            def notification(client, target, large_motor, small_motor, led_number, user_data):
                rumble_callback(int(large_motor), int(small_motor))
            self._notification = notification
            self.pad.register_notification(callback_function=notification)
        self.emergency_reset()

    @staticmethod
    def axis(value: float) -> int:
        value = max(-1.0, min(1.0, value))
        return round(value * (32767 if value >= 0 else 32768))

    def apply(self, state: VirtualState) -> None:
        for button in state.buttons - self.pressed:
            if button in self.BUTTONS: self.pad.press_button(getattr(self.vg.XUSB_BUTTON, self.BUTTONS[button]))
        for button in self.pressed - state.buttons:
            if button in self.BUTTONS: self.pad.release_button(getattr(self.vg.XUSB_BUTTON, self.BUTTONS[button]))
        self.pressed = set(state.buttons)
        self.pad.left_joystick(self.axis(state.left_stick[0]), self.axis(state.left_stick[1]))
        self.pad.right_joystick(self.axis(state.right_stick[0]), self.axis(state.right_stick[1]))
        self.pad.left_trigger(round(max(0, min(1, state.left_trigger)) * 255))
        self.pad.right_trigger(round(max(0, min(1, state.right_trigger)) * 255))
        self.pad.update()

    def emergency_reset(self) -> None:
        self.pad.reset(); self.pad.update(); self.pressed.clear()
    def close(self) -> None:
        self.emergency_reset()
        if self._rumble_callback: self.pad.unregister_notification()
