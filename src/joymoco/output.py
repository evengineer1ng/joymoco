from __future__ import annotations

from abc import ABC, abstractmethod

from .model import VirtualState

# joymoco's own virtual Xbox 360 pad reports this USB product ID (vendor stays Microsoft's 0x045E, so games and
# XInput treat it as an ordinary 360 pad). Input discovery skips any pad with it: reading our own output back
# in is a feedback loop that latches every button ever pressed, and Windows turns a pad holding buttons into
# repeating UI-navigation keys (focus flicker in the search box / Terminal). The XInput slot lookup
# (vigem_target_x360_get_user_index) can't be used for this: on some machines it always fails.
OWN_PAD_VID, OWN_PAD_PID = 0x045E, 0x7A6D


def _own_x360_pad():
    """A vgamepad VX360Gamepad that carries OWN_PAD_PID (falls back to a plain one if that isn't possible)."""
    import vgamepad as vg
    try:
        import time
        from ctypes import CFUNCTYPE, c_ubyte, c_void_p
        from vgamepad.win import virtual_gamepad as vgm
        from vgamepad.win import vigem_client as vcli
    except ImportError:
        return vg.VX360Gamepad()

    class MarkedX360(vgm.VX360Gamepad):
        def __init__(self) -> None:
            # Same as VGamepad.__init__, plus the product ID set before the pad is plugged in, and a short wait
            # for the attach instead of an immediate assert (the custom-ID pad can take a moment to enumerate).
            self.vbus = vgm.VBUS; self._busp = self.vbus.get_busp()
            self._devicep = vcli.vigem_target_x360_alloc()
            vcli.vigem_target_set_vid(self._devicep, OWN_PAD_VID)
            vcli.vigem_target_set_pid(self._devicep, OWN_PAD_PID)
            self.CMPFUNC = CFUNCTYPE(None, c_void_p, c_void_p, c_ubyte, c_ubyte, c_ubyte, c_void_p)
            self.cmp_func = None
            err = vcli.vigem_target_add(self._busp, self._devicep)
            deadline = time.monotonic() + 3.0
            while not vcli.vigem_target_is_attached(self._devicep) and time.monotonic() < deadline:
                time.sleep(.05)
            if not vcli.vigem_target_is_attached(self._devicep):
                raise RuntimeError(f"The virtual device could not connect to ViGEmBus (error {err:#x}).")
            self.report = self.get_default_report(); self.update()

    return MarkedX360()


class VirtualGamepadService(ABC):
    @abstractmethod
    def apply(self, state: VirtualState) -> None: ...
    @abstractmethod
    def emergency_reset(self) -> None: ...
    @abstractmethod
    def close(self) -> None: ...
    def xinput_slot(self) -> int | None:
        """XInput user index (0-3) of this app's own virtual pad, so input discovery can skip it."""
        return None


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
        "home": "XUSB_GAMEPAD_GUIDE",
        "lb": "XUSB_GAMEPAD_LEFT_SHOULDER", "rb": "XUSB_GAMEPAD_RIGHT_SHOULDER",
        "back": "XUSB_GAMEPAD_BACK", "start": "XUSB_GAMEPAD_START", "ls": "XUSB_GAMEPAD_LEFT_THUMB",
        "rs": "XUSB_GAMEPAD_RIGHT_THUMB", "dpad_up": "XUSB_GAMEPAD_DPAD_UP", "dpad_down": "XUSB_GAMEPAD_DPAD_DOWN",
        "dpad_left": "XUSB_GAMEPAD_DPAD_LEFT", "dpad_right": "XUSB_GAMEPAD_DPAD_RIGHT",
    }
    def __init__(self, rumble_callback=None) -> None:
        import vgamepad as vg
        self.vg, self.pad, self.pressed = vg, _own_x360_pad(), set()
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

    def xinput_slot(self) -> int | None:
        # Our own pad shows up to SDL as "XInput#<slot>". Reading it back in (rig mode folds every Xbox pad into
        # the rig) is a feedback loop that latches every button ever pressed: Windows then sees a pad holding
        # all buttons and moves focus in the search box / Terminal tabs non-stop.
        try:
            import ctypes
            from vgamepad.win import vigem_client as vcli
            index = ctypes.c_ulong(0)
            err = vcli.vigem_target_x360_get_user_index(self.pad.vbus.get_busp(), self.pad._devicep, ctypes.byref(index))
            return int(index.value) if err == 0x20000000 else None   # VIGEM_ERROR_NONE
        except Exception:
            return None

    def emergency_reset(self) -> None:
        self.pad.reset(); self.pad.update(); self.pressed.clear()
    def close(self) -> None:
        self.emergency_reset()
        if self._rumble_callback: self.pad.unregister_notification()
