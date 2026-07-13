from __future__ import annotations

import math
import ctypes
import os
import threading
from abc import ABC, abstractmethod
from collections.abc import Callable
from pathlib import Path
from time import perf_counter, perf_counter_ns, sleep

from .model import Hand, SensorSample, Vector3


SampleCallback = Callable[[SensorSample], None]


class JoyConDeviceService(ABC):
    @abstractmethod
    def start(self, callback: SampleCallback) -> None: ...
    @abstractmethod
    def stop(self) -> None: ...
    @abstractmethod
    def rumble(self, hand: Hand, low: float, high: float, duration_ms: int) -> None: ...


class SdlJoyConService(JoyConDeviceService):
    """Poll two individual Joy-Cons through SDL3's maintained HIDAPI backend."""

    SDL_INIT_GAMEPAD = 0x00002000
    SENSOR_ACCEL, SENSOR_GYRO = 1, 2
    TYPE_PS4, TYPE_PS5, TYPE_SWITCH_PRO = 5, 6, 7
    TYPE_JOYCON_LEFT, TYPE_JOYCON_RIGHT = 8, 9
    AXIS_LEFT_X, AXIS_LEFT_Y = 0, 1
    BUTTONS = {
        0: "b", 1: "a", 2: "y", 3: "x", 4: "minus", 5: "home", 6: "plus",
        7: "stick", 9: "shoulder", 10: "shoulder", 11: "dpad_up", 12: "dpad_down", 13: "dpad_left", 14: "dpad_right",
        15: "capture", 16: "sr", 17: "sl", 18: "sl", 19: "sr",
    }

    def __init__(self, library_path: str | None = None, poll_hz: int = 200, assignments: dict | None = None) -> None:
        self.library_path = library_path
        self.poll_hz = max(30, min(250, poll_hz))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._sdl = None
        self._pads: dict[Hand, ctypes.c_void_p] = {}
        self._ids: dict[Hand, int] = {}
        self._orientation = {hand: Vector3() for hand in Hand}
        self._last_ns = {hand: 0 for hand in Hand}
        self._sequence = 0
        self._callback: SampleCallback | None = None
        self.assignments = dict(assignments or {})
        self.device_catalog: dict[str, dict] = {}
        self.active_keys: dict[Hand, str] = {}
        self._rediscover = False

    def _load(self):
        bundled = Path(__file__).resolve().parents[2] / "SDL3.dll"
        candidates = [self.library_path, os.environ.get("JOYMOCO_SDL3_PATH"), str(bundled), "SDL3.dll"]
        error = None
        for candidate in filter(None, candidates):
            try:
                dll = ctypes.CDLL(candidate)
                self._bind(dll)
                return dll
            except OSError as exc:
                error = exc
        raise RuntimeError("SDL3.dll was not found. Install SDL3 or set JOYMOCO_SDL3_PATH.") from error

    @staticmethod
    def _bind(dll) -> None:
        p, i, b = ctypes.c_void_p, ctypes.c_int, ctypes.c_bool
        dll.SDL_Init.argtypes, dll.SDL_Init.restype = [ctypes.c_uint32], b
        dll.SDL_Quit.argtypes = []
        dll.SDL_GetError.argtypes, dll.SDL_GetError.restype = [], ctypes.c_char_p
        dll.SDL_SetHint.argtypes, dll.SDL_SetHint.restype = [ctypes.c_char_p, ctypes.c_char_p], b
        dll.SDL_GetGamepads.argtypes, dll.SDL_GetGamepads.restype = [ctypes.POINTER(i)], ctypes.POINTER(ctypes.c_uint32)
        dll.SDL_free.argtypes = [p]
        dll.SDL_GetGamepadTypeForID.argtypes, dll.SDL_GetGamepadTypeForID.restype = [ctypes.c_uint32], i
        dll.SDL_GetGamepadNameForID.argtypes, dll.SDL_GetGamepadNameForID.restype = [ctypes.c_uint32], ctypes.c_char_p
        dll.SDL_GetGamepadPlayerIndexForID.argtypes, dll.SDL_GetGamepadPlayerIndexForID.restype = [ctypes.c_uint32], i
        dll.SDL_OpenGamepad.argtypes, dll.SDL_OpenGamepad.restype = [ctypes.c_uint32], p
        dll.SDL_GetGamepadSerial.argtypes, dll.SDL_GetGamepadSerial.restype = [p], ctypes.c_char_p
        dll.SDL_CloseGamepad.argtypes = [p]
        dll.SDL_GamepadConnected.argtypes, dll.SDL_GamepadConnected.restype = [p], b
        dll.SDL_UpdateGamepads.argtypes = []
        dll.SDL_GetGamepadAxis.argtypes, dll.SDL_GetGamepadAxis.restype = [p, i], ctypes.c_int16
        dll.SDL_GetGamepadButton.argtypes, dll.SDL_GetGamepadButton.restype = [p, i], b
        dll.SDL_GamepadHasSensor.argtypes, dll.SDL_GamepadHasSensor.restype = [p, i], b
        dll.SDL_SetGamepadSensorEnabled.argtypes, dll.SDL_SetGamepadSensorEnabled.restype = [p, i, b], b
        dll.SDL_GetGamepadSensorData.argtypes, dll.SDL_GetGamepadSensorData.restype = [p, i, ctypes.POINTER(ctypes.c_float), i], b
        dll.SDL_GetGamepadPowerInfo.argtypes, dll.SDL_GetGamepadPowerInfo.restype = [p, ctypes.POINTER(i)], i
        dll.SDL_RumbleGamepad.argtypes, dll.SDL_RumbleGamepad.restype = [p, ctypes.c_uint16, ctypes.c_uint16, ctypes.c_uint32], b

    def start(self, callback: SampleCallback) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._sdl = self._load()
        self._sdl.SDL_SetHint(b"SDL_JOYSTICK_ENHANCED_REPORTS", b"1")
        self._sdl.SDL_SetHint(b"SDL_JOYSTICK_HIDAPI_COMBINE_JOY_CONS", b"0")
        self._sdl.SDL_SetHint(b"SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS", b"1")
        if not self._sdl.SDL_Init(self.SDL_INIT_GAMEPAD):
            raise RuntimeError("SDL gamepad initialization failed: " + self._error())
        self._callback, self._stop = callback, threading.Event()
        self._thread = threading.Thread(target=self._loop, name="joycon-sdl3", daemon=True)
        self._thread.start()

    def _error(self) -> str:
        raw = self._sdl.SDL_GetError() if self._sdl else None
        return raw.decode("utf-8", "replace") if raw else "unknown SDL error"

    def _discover(self) -> None:
        count = ctypes.c_int()
        ids = self._sdl.SDL_GetGamepads(ctypes.byref(count))
        try:
            entries = []
            catalog = {}
            for index in range(count.value):
                instance_id = int(ids[index]); pad_type = self._sdl.SDL_GetGamepadTypeForID(instance_id)
                if pad_type not in {self.TYPE_PS4, self.TYPE_PS5, self.TYPE_SWITCH_PRO, self.TYPE_JOYCON_LEFT, self.TYPE_JOYCON_RIGHT}:
                    continue
                probe = self._sdl.SDL_OpenGamepad(instance_id)
                raw_serial = self._sdl.SDL_GetGamepadSerial(probe) if probe else None
                serial = raw_serial.decode("utf-8", "replace") if raw_serial else f"sdl-{instance_id}"
                raw_name = self._sdl.SDL_GetGamepadNameForID(instance_id)
                name = raw_name.decode("utf-8", "replace") if raw_name else "Motion controller"
                player = self._sdl.SDL_GetGamepadPlayerIndexForID(instance_id)
                if probe: self._sdl.SDL_CloseGamepad(probe)
                entries.append((instance_id, pad_type, serial, player))
                catalog[serial] = {"key": serial, "name": name, "player": player, "type": pad_type}
            self.device_catalog = catalog
            desired: dict[int, Hand] = {}
            manual = {Hand(name): key for name, key in self.assignments.items() if name in {h.value for h in Hand} and key not in {None, "auto"}}
            by_key = {serial: instance_id for instance_id, _, serial, _ in entries}
            for hand, key in manual.items():
                if key in by_key: desired[by_key[key]] = hand
            unassigned = [(instance_id, pad_type, serial, player) for instance_id, pad_type, serial, player in entries if instance_id not in desired]
            for instance_id, pad_type, serial, player in unassigned:
                if pad_type == self.TYPE_JOYCON_LEFT and Hand.LEFT not in desired.values(): desired[instance_id] = Hand.LEFT
                elif pad_type == self.TYPE_JOYCON_RIGHT and Hand.RIGHT not in desired.values(): desired[instance_id] = Hand.RIGHT
            generic = sorted((entry for entry in unassigned if entry[1] in {self.TYPE_PS4, self.TYPE_PS5, self.TYPE_SWITCH_PRO} and entry[0] not in desired), key=lambda entry: (entry[3] if entry[3] >= 0 else 99, entry[0]))
            if len(generic) == 1 and not desired:
                desired[generic[0][0]] = Hand.PRIMARY
            else:
                for instance_id, _, _, player in generic:
                    preferred = Hand.LEFT if player in {0, 1} else Hand.RIGHT if player == 2 else None
                    if preferred and preferred not in desired.values(): desired[instance_id] = preferred
                    elif Hand.LEFT not in desired.values(): desired[instance_id] = Hand.LEFT
                    elif Hand.RIGHT not in desired.values(): desired[instance_id] = Hand.RIGHT
            for hand, instance_id in list(self._ids.items()):
                if desired.get(instance_id) == hand:
                    continue
                if self._callback: self._callback(SensorSample(hand=hand, sequence=self._sequence, connected=False))
                self._sdl.SDL_CloseGamepad(self._pads.pop(hand)); self._ids.pop(hand, None)
            for instance_id, hand in desired.items():
                if hand in self._pads:
                    continue
                pad = self._sdl.SDL_OpenGamepad(instance_id)
                if not pad:
                    continue
                if hand == Hand.PRIMARY and not (
                    self._sdl.SDL_GamepadHasSensor(pad, self.SENSOR_ACCEL)
                    and self._sdl.SDL_GamepadHasSensor(pad, self.SENSOR_GYRO)
                ):
                    self._sdl.SDL_CloseGamepad(pad)
                    continue
                self._pads[hand], self._ids[hand] = pad, instance_id
                self.active_keys[hand] = next((serial for ident, _, serial, _ in entries if ident == instance_id), f"sdl-{instance_id}")
                for sensor in (self.SENSOR_ACCEL, self.SENSOR_GYRO):
                    if self._sdl.SDL_GamepadHasSensor(pad, sensor):
                        self._sdl.SDL_SetGamepadSensorEnabled(pad, sensor, True)
        finally:
            if ids: self._sdl.SDL_free(ids)

    def _loop(self) -> None:
        try:
            next_discovery = 0.0
            while not self._stop.is_set():
                now = perf_counter()
                if now >= next_discovery:
                    if self._rediscover:
                        for hand, pad in list(self._pads.items()):
                            if self._callback: self._callback(SensorSample(hand=hand, connected=False))
                            self._sdl.SDL_CloseGamepad(pad)
                        self._pads.clear(); self._ids.clear(); self.active_keys.clear(); self._rediscover = False
                    self._disconnect_missing(); self._discover(); next_discovery = now + 1.0
                self._sdl.SDL_UpdateGamepads()
                for hand, pad in list(self._pads.items()):
                    if self._sdl.SDL_GamepadConnected(pad): self._emit(hand, pad)
                sleep(1.0 / self.poll_hz)
        except Exception as exc:
            if self._callback:
                for hand in Hand:
                    self._callback(SensorSample(hand=hand, connected=False, buttons=frozenset({f"error:{exc}"})))

    def _disconnect_missing(self) -> None:
        for hand, pad in list(self._pads.items()):
            if self._sdl.SDL_GamepadConnected(pad): continue
            if self._callback: self._callback(SensorSample(hand=hand, sequence=self._sequence, connected=False))
            self._sdl.SDL_CloseGamepad(pad); self._pads.pop(hand); self._ids.pop(hand, None)
            self.active_keys.pop(hand, None)

    def _sensor(self, pad, kind: int) -> Vector3:
        data = (ctypes.c_float * 3)()
        return Vector3(*data) if not self._sdl.SDL_GetGamepadSensorData(pad, kind, data, 3) else Vector3(float(data[0]), float(data[1]), float(data[2]))

    @staticmethod
    def _axis(raw: int) -> float:
        return max(-1.0, min(1.0, raw / (32767 if raw >= 0 else 32768)))

    def _emit(self, hand: Hand, pad) -> None:
        timestamp_ns = perf_counter_ns()
        accel_ms2, gyro_rad = self._sensor(pad, self.SENSOR_ACCEL), self._sensor(pad, self.SENSOR_GYRO)
        accel = accel_ms2.scaled(1 / 9.80665)
        gyro = gyro_rad.scaled(180 / math.pi)
        dt = min(.05, max(0.0, (timestamp_ns - self._last_ns[hand]) / 1e9)) if self._last_ns[hand] else 0.0
        old = self._orientation[hand]
        integrated = Vector3(old.x + gyro.x * dt, old.y + gyro.y * dt, old.z + gyro.z * dt)
        if abs(accel.x) + abs(accel.y) + abs(accel.z) > .1:
            pitch = math.degrees(math.atan2(accel.y, math.sqrt(accel.x ** 2 + accel.z ** 2)))
            roll = math.degrees(math.atan2(-accel.x, accel.z))
            integrated = Vector3(integrated.x * .98 + pitch * .02, integrated.y * .98 + roll * .02, integrated.z)
        self._orientation[hand], self._last_ns[hand] = integrated, timestamp_ns
        battery = ctypes.c_int(-1); self._sdl.SDL_GetGamepadPowerInfo(pad, ctypes.byref(battery))
        buttons = frozenset(name for index, name in self.BUTTONS.items() if self._sdl.SDL_GetGamepadButton(pad, index))
        sample = SensorSample(hand=hand, timestamp_ns=timestamp_ns, sequence=self._sequence, buttons=buttons,
            stick_x=self._axis(self._sdl.SDL_GetGamepadAxis(pad, self.AXIS_LEFT_X)),
            stick_y=-self._axis(self._sdl.SDL_GetGamepadAxis(pad, self.AXIS_LEFT_Y)), gyro_dps=gyro,
            acceleration_g=accel, orientation_deg=integrated, battery_percent=battery.value if battery.value >= 0 else None)
        self._sequence += 1
        if self._callback: self._callback(sample)

    def stop(self) -> None:
        self._stop.set()
        if self._thread: self._thread.join(timeout=2)
        if self._sdl:
            for pad in self._pads.values(): self._sdl.SDL_CloseGamepad(pad)
            self._pads.clear(); self._sdl.SDL_Quit(); self._sdl = None

    def rumble(self, hand: Hand, low: float, high: float, duration_ms: int) -> None:
        pad = self._pads.get(hand) or self._pads.get(Hand.PRIMARY)
        if not pad: raise RuntimeError(f"{hand.value} Joy-Con is not connected")
        low_u16, high_u16 = (round(max(0, min(1, value)) * 65535) for value in (low, high))
        if not self._sdl.SDL_RumbleGamepad(pad, low_u16, high_u16, max(0, duration_ms)):
            raise RuntimeError(f"Joy-Con rumble failed: {self._error()}")

    def set_assignments(self, assignments: dict) -> None:
        self.assignments = dict(assignments)
        self._rediscover = True
