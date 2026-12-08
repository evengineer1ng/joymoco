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
from .output import OWN_PAD_PID, OWN_PAD_VID
from .takes import SDL_EVENT_SIZE, RawSensorReading, parse_sdl_sensor_event, sdl_units
from .rig import GAMEPAD_RIG_AXES, GAMEPAD_RIG_BUTTONS, RawRigDevice, auto_rig_config, combine_rig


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

    SDL_INIT_JOYSTICK, SDL_INIT_GAMEPAD = 0x00000200, 0x00002000
    SENSOR_ACCEL, SENSOR_GYRO = 1, 2
    TYPE_XBOX360, TYPE_XBOXONE = 2, 3
    TYPE_PS4, TYPE_PS5, TYPE_SWITCH_PRO = 5, 6, 7
    TYPE_JOYCON_LEFT, TYPE_JOYCON_RIGHT = 8, 9
    AXIS_LEFT_X, AXIS_LEFT_Y, AXIS_RIGHT_X, AXIS_RIGHT_Y = 0, 1, 2, 3
    AXIS_LEFT_TRIGGER, AXIS_RIGHT_TRIGGER = 4, 5
    BUTTONS = {
        0: "b", 1: "a", 2: "y", 3: "x", 4: "minus", 5: "home", 6: "plus",
        7: "ls", 8: "rs", 9: "shoulder", 10: "shoulder", 11: "dpad_up", 12: "dpad_down", 13: "dpad_left", 14: "dpad_right",
        15: "capture", 16: "sr", 17: "sl", 18: "sl", 19: "sr",
    }
    # A plain gamepad (e.g. Xbox controller) reads with its own straight SDL-position labels rather than
    # the Nintendo-label convention above, so passthrough to the virtual Xbox output needs no translation.
    GAMEPAD_BUTTONS = {
        0: "a", 1: "b", 2: "x", 3: "y", 4: "back", 5: "home", 6: "start",
        7: "ls", 8: "rs", 9: "lb", 10: "rb", 11: "dpad_up", 12: "dpad_down", 13: "dpad_left", 14: "dpad_right",
    }
    PRIMARY_BUTTONS = {
        0: "b", 1: "a", 2: "y", 3: "x", 4: "minus", 5: "home", 6: "plus",
        7: "ls", 8: "rs", 9: "lb", 10: "rb", 11: "dpad_up", 12: "dpad_down",
        13: "dpad_left", 14: "dpad_right", 15: "capture",
        # Artemis/Apollo's DS4 transport commonly carries the Switch Capture button as the DS4
        # touchpad-click button. AntiMicro reports it as one-based "button 21"; SDL exposes the same
        # control at zero-based gamepad button index 20.
        20: "capture",
    }

    def __init__(self, library_path: str | None = None, poll_hz: int = 200, assignments: dict | None = None,
                 rig: dict | None = None) -> None:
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
        self.rig = dict(rig or {})
        self._rig_active = False
        self.rig_catalog: dict[str, dict] = {}
        self._rig_handles: dict[str, ctypes.c_void_p] = {}
        # Xbox-class pads folded into the rig (key "gamepad:<serial>") rather than holding the controller
        # slot on their own, so a handheld pad and a wheel/pedal set can both feed the one Xbox output.
        self._rig_pads: dict[str, ctypes.c_void_p] = {}
        self._rig_pad_ids: dict[str, int] = {}
        # Auto rig mode: when each raw device was opened, and its axes' resting values (learned 1 s later,
        # once SDL has real reports instead of its initial zeros) so pedals of either polarity read released.
        self._rig_opened: dict[str, float] = {}
        self._rig_rest: dict[tuple[str, int], int] = {}
        # Returns the XInput slot of this app's own virtual Xbox pad (or None); that pad is never read as input.
        self.own_xinput_slot: Callable[[], int | None] | None = None
        # Raw sensor stream (Take Lab): every gyro/accel report SDL queues as an event, with the device's own
        # sample clock -- the polled path above only sees the latest value at each poll. Events are drained
        # every loop whether or not anyone listens, so SDL's queue never fills up and starts dropping them.
        self.raw_listener: Callable[[RawSensorReading], None] | None = None
        self.raw_status = {"events": 0, "sensor": 0, "matched": 0, "unmatched": 0}
        self._event_buffer = None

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
        dll.SDL_GetJoysticks.argtypes, dll.SDL_GetJoysticks.restype = [ctypes.POINTER(i)], ctypes.POINTER(ctypes.c_uint32)
        dll.SDL_IsGamepad.argtypes, dll.SDL_IsGamepad.restype = [ctypes.c_uint32], b
        dll.SDL_GetJoystickNameForID.argtypes, dll.SDL_GetJoystickNameForID.restype = [ctypes.c_uint32], ctypes.c_char_p
        dll.SDL_OpenJoystick.argtypes, dll.SDL_OpenJoystick.restype = [ctypes.c_uint32], p
        dll.SDL_GetJoystickSerial.argtypes, dll.SDL_GetJoystickSerial.restype = [p], ctypes.c_char_p
        dll.SDL_CloseJoystick.argtypes = [p]
        dll.SDL_JoystickConnected.argtypes, dll.SDL_JoystickConnected.restype = [p], b
        dll.SDL_GetNumJoystickAxes.argtypes, dll.SDL_GetNumJoystickAxes.restype = [p], i
        dll.SDL_GetNumJoystickHats.argtypes, dll.SDL_GetNumJoystickHats.restype = [p], i
        dll.SDL_GetJoystickHat.argtypes, dll.SDL_GetJoystickHat.restype = [p, i], ctypes.c_uint8
        dll.SDL_GetNumJoystickButtons.argtypes, dll.SDL_GetNumJoystickButtons.restype = [p], i
        dll.SDL_GetJoystickAxis.argtypes, dll.SDL_GetJoystickAxis.restype = [p, i], ctypes.c_int16
        dll.SDL_GetJoystickButton.argtypes, dll.SDL_GetJoystickButton.restype = [p, i], b
        dll.SDL_UpdateJoysticks.argtypes = []
        dll.SDL_free.argtypes = [p]
        dll.SDL_GetGamepadTypeForID.argtypes, dll.SDL_GetGamepadTypeForID.restype = [ctypes.c_uint32], i
        dll.SDL_GetGamepadNameForID.argtypes, dll.SDL_GetGamepadNameForID.restype = [ctypes.c_uint32], ctypes.c_char_p
        dll.SDL_GetGamepadPathForID.argtypes, dll.SDL_GetGamepadPathForID.restype = [ctypes.c_uint32], ctypes.c_char_p
        dll.SDL_GetGamepadVendorForID.argtypes, dll.SDL_GetGamepadVendorForID.restype = [ctypes.c_uint32], ctypes.c_uint16
        dll.SDL_GetGamepadProductForID.argtypes, dll.SDL_GetGamepadProductForID.restype = [ctypes.c_uint32], ctypes.c_uint16
        dll.SDL_GetGamepadPlayerIndexForID.argtypes, dll.SDL_GetGamepadPlayerIndexForID.restype = [ctypes.c_uint32], i
        dll.SDL_OpenGamepad.argtypes, dll.SDL_OpenGamepad.restype = [ctypes.c_uint32], p
        dll.SDL_GetGamepadSerial.argtypes, dll.SDL_GetGamepadSerial.restype = [p], ctypes.c_char_p
        dll.SDL_CloseGamepad.argtypes = [p]
        dll.SDL_GamepadConnected.argtypes, dll.SDL_GamepadConnected.restype = [p], b
        dll.SDL_UpdateGamepads.argtypes = []
        dll.SDL_GetGamepadAxis.argtypes, dll.SDL_GetGamepadAxis.restype = [p, i], ctypes.c_int16
        dll.SDL_GetGamepadButton.argtypes, dll.SDL_GetGamepadButton.restype = [p, i], b
        dll.SDL_GetNumGamepadTouchpads.argtypes, dll.SDL_GetNumGamepadTouchpads.restype = [p], i
        dll.SDL_GetGamepadTouchpadFinger.argtypes = [p, i, i, ctypes.POINTER(b), ctypes.POINTER(ctypes.c_float),
            ctypes.POINTER(ctypes.c_float), ctypes.POINTER(ctypes.c_float)]
        dll.SDL_GetGamepadTouchpadFinger.restype = b
        dll.SDL_GamepadHasSensor.argtypes, dll.SDL_GamepadHasSensor.restype = [p, i], b
        dll.SDL_SetGamepadSensorEnabled.argtypes, dll.SDL_SetGamepadSensorEnabled.restype = [p, i, b], b
        dll.SDL_GetGamepadSensorData.argtypes, dll.SDL_GetGamepadSensorData.restype = [p, i, ctypes.POINTER(ctypes.c_float), i], b
        dll.SDL_GetGamepadPowerInfo.argtypes, dll.SDL_GetGamepadPowerInfo.restype = [p, ctypes.POINTER(i)], i
        dll.SDL_RumbleGamepad.argtypes, dll.SDL_RumbleGamepad.restype = [p, ctypes.c_uint16, ctypes.c_uint16, ctypes.c_uint32], b
        dll.SDL_PeepEvents.argtypes, dll.SDL_PeepEvents.restype = [p, i, i, ctypes.c_uint32, ctypes.c_uint32], i
        dll.SDL_GetTicksNS.argtypes, dll.SDL_GetTicksNS.restype = [], ctypes.c_uint64

    def start(self, callback: SampleCallback) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._sdl = self._load()
        self._sdl.SDL_SetHint(b"SDL_JOYSTICK_ENHANCED_REPORTS", b"1")
        self._sdl.SDL_SetHint(b"SDL_JOYSTICK_HIDAPI_COMBINE_JOY_CONS", b"0")
        self._sdl.SDL_SetHint(b"SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS", b"1")
        if not self._sdl.SDL_Init(self.SDL_INIT_GAMEPAD | self.SDL_INIT_JOYSTICK):
            raise RuntimeError("SDL gamepad initialization failed: " + self._error())
        self._callback, self._stop = callback, threading.Event()
        self._thread = threading.Thread(target=self._loop, name="joycon-sdl3", daemon=True)
        self._thread.start()

    def _error(self) -> str:
        raw = self._sdl.SDL_GetError() if self._sdl else None
        return raw.decode("utf-8", "replace") if raw else "unknown SDL error"

    def _discover(self) -> None:
        self._discover_rig()
        count = ctypes.c_int()
        ids = self._sdl.SDL_GetGamepads(ctypes.byref(count))
        try:
            entries = []
            catalog = {}
            own = self.own_xinput_slot() if self.own_xinput_slot else None
            own_path = None if own is None else f"XInput#{own}".encode()
            for index in range(count.value):
                instance_id = int(ids[index]); pad_type = self._sdl.SDL_GetGamepadTypeForID(instance_id)
                if pad_type not in {self.TYPE_XBOX360, self.TYPE_XBOXONE, self.TYPE_PS4, self.TYPE_PS5,
                        self.TYPE_SWITCH_PRO, self.TYPE_JOYCON_LEFT, self.TYPE_JOYCON_RIGHT}:
                    continue
                # Our own virtual output pad (or one left behind by an earlier run): reading it back would latch
                # every button. It is recognised by its product ID; the XInput slot check is a fallback.
                if (self._sdl.SDL_GetGamepadVendorForID(instance_id), self._sdl.SDL_GetGamepadProductForID(instance_id)) == (OWN_PAD_VID, OWN_PAD_PID):
                    continue
                if own_path and self._sdl.SDL_GetGamepadPathForID(instance_id) == own_path:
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
            hand_names = {h.value for h in Hand}
            # "none" pins a slot permanently empty so an unexpected extra controller can never
            # auto-fill it and double up whatever that slot's mappings/gestures drive.
            blocked = {Hand(name) for name, key in self.assignments.items() if name in hand_names and key == "none"}
            manual = {Hand(name): key for name, key in self.assignments.items() if name in hand_names and key not in {None, "auto", "none"}}
            by_key = {serial: instance_id for instance_id, _, serial, _ in entries}
            for hand, key in manual.items():
                # With a rig, the rig sample owns the controller slot. A pad pinned there as well would send a
                # second CONTROLLER stream that alternates with the rig's (e.g. LB on/off at ~175 Hz), so it
                # joins the rig as a gamepad:* source instead.
                if hand == Hand.CONTROLLER and self.rig.get("enabled") and self._rig_handles: continue
                if key in by_key: desired[by_key[key]] = hand
            def available(hand: Hand) -> bool:
                return hand not in blocked and hand not in desired.values()
            unassigned = [(instance_id, pad_type, serial, player) for instance_id, pad_type, serial, player in entries if instance_id not in desired]
            for instance_id, pad_type, serial, player in unassigned:
                # A second same-handedness Joy-Con is worn on that leg by default (pocket motion), keeping
                # the first-seen Joy-Con of each handedness consistently the hand-held one.
                if pad_type == self.TYPE_JOYCON_LEFT:
                    if available(Hand.LEFT): desired[instance_id] = Hand.LEFT
                    elif available(Hand.LEFT_LEG): desired[instance_id] = Hand.LEFT_LEG
                elif pad_type == self.TYPE_JOYCON_RIGHT:
                    if available(Hand.RIGHT): desired[instance_id] = Hand.RIGHT
                    elif available(Hand.RIGHT_LEG): desired[instance_id] = Hand.RIGHT_LEG
                # A plain gamepad (Xbox controller etc.) has no motion sensor to contribute; it's a
                # button/stick/trigger passthrough source held in both hands, not a per-hand slot.
                elif pad_type in {self.TYPE_XBOX360, self.TYPE_XBOXONE} and available(Hand.CONTROLLER) and not self._rig_handles:
                    desired[instance_id] = Hand.CONTROLLER
            generic = sorted((entry for entry in unassigned if entry[1] in {self.TYPE_PS4, self.TYPE_PS5, self.TYPE_SWITCH_PRO} and entry[0] not in desired), key=lambda entry: (entry[3] if entry[3] >= 0 else 99, entry[0]))
            if len(generic) == 1 and not desired and available(Hand.PRIMARY):
                desired[generic[0][0]] = Hand.PRIMARY
            else:
                for instance_id, _, _, player in generic:
                    preferred = Hand.LEFT if player in {0, 1} else Hand.RIGHT if player == 2 else None
                    if preferred and available(preferred): desired[instance_id] = preferred
                    elif available(Hand.LEFT): desired[instance_id] = Hand.LEFT
                    elif available(Hand.RIGHT): desired[instance_id] = Hand.RIGHT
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
            self._discover_rig_gamepads(entries, catalog, desired)
            if os.environ.get("JOYMOCO_TRACE"):
                with open(os.environ["JOYMOCO_TRACE"], "a", encoding="utf-8") as trace:
                    trace.write(f"{perf_counter():.1f} own={own} entries={[(e[0], e[2]) for e in entries]} "
                                f"hands={ {h.value: i for i, h in desired.items()} } rig_pads={self._rig_pad_ids}\n")
        finally:
            if ids: self._sdl.SDL_free(ids)

    def _discover_rig_gamepads(self, entries, catalog: dict, desired: dict[int, Hand]) -> None:
        # An Xbox pad that no hand slot claimed (the slot is pinned "none", or a wheel already owns the
        # controller slot) joins the rig as a "gamepad:<serial>" device whenever the rig is enabled, so a
        # handheld pad kept beside a sim rig reaches the same virtual Xbox controller as the wheel.
        wanted = {}
        if self.rig.get("enabled"):
            for instance_id, pad_type, serial, _ in entries:
                if pad_type in {self.TYPE_XBOX360, self.TYPE_XBOXONE} and instance_id not in desired:
                    wanted[f"gamepad:{serial}"] = (instance_id, catalog[serial]["name"])
        for key in list(self._rig_pads):
            if key not in wanted or self._rig_pad_ids.get(key) != wanted[key][0]:
                self._sdl.SDL_CloseGamepad(self._rig_pads.pop(key)); self._rig_pad_ids.pop(key, None); self.rig_catalog.pop(key, None)
        for key, (instance_id, name) in wanted.items():
            if key in self._rig_pads: continue
            pad = self._sdl.SDL_OpenGamepad(instance_id)
            if not pad: continue
            self._rig_pads[key], self._rig_pad_ids[key] = pad, instance_id
            self.rig_catalog[key] = {"key": key, "name": name, "axes": len(GAMEPAD_RIG_AXES),
                                     "buttons": len(GAMEPAD_RIG_BUTTONS), "gamepad": True}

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
                self._sdl.SDL_UpdateJoysticks()
                self._drain_events()
                for hand, pad in list(self._pads.items()):
                    if self._sdl.SDL_GamepadConnected(pad): self._emit(hand, pad)
                if self._rig_handles or self._rig_pads or self.rig.get("enabled"): self._emit_rig()
                sleep(1.0 / self.poll_hz)
        except Exception as exc:
            if self._callback:
                for hand in Hand:
                    self._callback(SensorSample(hand=hand, connected=False, buttons=frozenset({f"error:{exc}"})))

    SDL_GETEVENT, EVENT_BATCH = 2, 64

    def _drain_events(self) -> None:
        if self._event_buffer is None:
            self._event_buffer = ctypes.create_string_buffer(SDL_EVENT_SIZE * self.EVENT_BATCH)
        buffer, listener = self._event_buffer, self.raw_listener
        hands = {instance_id: hand for hand, instance_id in self._ids.items()}
        # SDL event timestamps are SDL_GetTicksNS(); move them onto the perf_counter_ns clock the samples use
        offset = perf_counter_ns() - int(self._sdl.SDL_GetTicksNS())
        while True:
            count = self._sdl.SDL_PeepEvents(buffer, self.EVENT_BATCH, self.SDL_GETEVENT, 0, 0xFFFFFFFF)
            if count <= 0: return
            self.raw_status["events"] += count
            raw = buffer.raw
            for index in range(count):
                event = parse_sdl_sensor_event(raw[index * SDL_EVENT_SIZE:(index + 1) * SDL_EVENT_SIZE])
                if not event: continue
                self.raw_status["sensor"] += 1
                timestamp, which, sensor, data, sensor_timestamp = event
                hand = hands.get(which)
                if hand is None or sensor not in (self.SENSOR_ACCEL, self.SENSOR_GYRO):
                    self.raw_status["unmatched"] += 1; continue
                self.raw_status["matched"] += 1
                if listener:
                    x, y, z = sdl_units(sensor, data)
                    try: listener(RawSensorReading(hand.value, sensor, timestamp + offset, sensor_timestamp, x, y, z))
                    except Exception: self.raw_listener = None
            if count < self.EVENT_BATCH: return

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

    def _touchpad_zone(self, pad) -> str | None:
        # A solo Joy-Con's SL/SR rail buttons have no equivalent on a real DS4, so a DS4-emulating bridge
        # (e.g. Switch2Connect) reports them as a touchpad tap on the left/right half instead of a plain
        # button bit. Read the first finger's position and fold it back into the same "sl"/"sr" names a
        # directly-connected Joy-Con already reports, so profiles don't need to know which path it came in on.
        if self._sdl.SDL_GetNumGamepadTouchpads(pad) <= 0: return None
        down, x, y, pressure = ctypes.c_bool(), ctypes.c_float(), ctypes.c_float(), ctypes.c_float()
        if not self._sdl.SDL_GetGamepadTouchpadFinger(pad, 0, 0, ctypes.pointer(down), ctypes.pointer(x), ctypes.pointer(y), ctypes.pointer(pressure)):
            return None
        if not down.value: return None
        return "sl" if x.value < 0.5 else "sr"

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
        table = self.GAMEPAD_BUTTONS if hand == Hand.CONTROLLER else self.PRIMARY_BUTTONS if hand == Hand.PRIMARY else self.BUTTONS
        buttons = set(name for index, name in table.items() if self._sdl.SDL_GetGamepadButton(pad, index))
        if table is self.BUTTONS:
            # Both bumpers read "shoulder" (a Joy-Con has one). Through a DS4 bridge a remapped rail can arrive as the
            # *other* bumper (e.g. right SL sent as L1), so each also gets its own name: "l" (L1) / "r" (R1).
            if self._sdl.SDL_GetGamepadButton(pad, 9): buttons.add("l")
            if self._sdl.SDL_GetGamepadButton(pad, 10): buttons.add("r")
        trigger_left = self._axis(self._sdl.SDL_GetGamepadAxis(pad, self.AXIS_LEFT_TRIGGER))
        trigger_right = self._axis(self._sdl.SDL_GetGamepadAxis(pad, self.AXIS_RIGHT_TRIGGER))
        # A Joy-Con's ZL/ZR have no analog travel; bridged through a DS4/PS4-shaped virtual pad (e.g.
        # Switch2Connect) they arrive purely as a fully-on/off L2/R2 axis with no separate button bit, so
        # profiles authored against real Joy-Con ZL/ZR presses would otherwise never fire. Synthesizing
        # "zl"/"zr" from the trigger axis keeps those digital-press mappings working regardless of source,
        # without taking anything away from whatever also wants the continuous trigger_left/right value.
        if trigger_left > .5: buttons.add("zl")
        if trigger_right > .5: buttons.add("zr")
        zone = self._touchpad_zone(pad)
        if zone: buttons.add(zone)
        sample = SensorSample(hand=hand, timestamp_ns=timestamp_ns, sequence=self._sequence, buttons=frozenset(buttons),
            stick_x=self._axis(self._sdl.SDL_GetGamepadAxis(pad, self.AXIS_LEFT_X)),
            stick_y=-self._axis(self._sdl.SDL_GetGamepadAxis(pad, self.AXIS_LEFT_Y)),
            stick2_x=self._axis(self._sdl.SDL_GetGamepadAxis(pad, self.AXIS_RIGHT_X)),
            stick2_y=-self._axis(self._sdl.SDL_GetGamepadAxis(pad, self.AXIS_RIGHT_Y)),
            trigger_left=trigger_left, trigger_right=trigger_right,
            gyro_dps=gyro, acceleration_g=accel, orientation_deg=integrated,
            battery_percent=battery.value if battery.value >= 0 else None)
        self._sequence += 1
        if self._callback: self._callback(sample)

    def stop(self) -> None:
        self._stop.set()
        if self._thread: self._thread.join(timeout=2)
        if self._sdl:
            for pad in self._pads.values(): self._sdl.SDL_CloseGamepad(pad)
            for joystick in self._rig_handles.values(): self._sdl.SDL_CloseJoystick(joystick)
            for pad in self._rig_pads.values(): self._sdl.SDL_CloseGamepad(pad)
            self._rig_handles.clear(); self._rig_pads.clear(); self._rig_pad_ids.clear()
            self._pads.clear(); self._sdl.SDL_Quit(); self._sdl = None

    def rumble(self, hand: Hand, low: float, high: float, duration_ms: int) -> None:
        pad = self._pads.get(hand) or self._pads.get(Hand.PRIMARY)
        if not pad and hand == Hand.CONTROLLER: pad = next(iter(self._rig_pads.values()), None)
        if not pad: raise RuntimeError(f"{hand.value} controller is not connected")
        low_u16, high_u16 = (round(max(0, min(1, value)) * 65535) for value in (low, high))
        if not self._sdl.SDL_RumbleGamepad(pad, low_u16, high_u16, max(0, duration_ms)):
            raise RuntimeError(f"Joy-Con rumble failed: {self._error()}")

    def set_assignments(self, assignments: dict) -> None:
        self.assignments = dict(assignments)
        self._rediscover = True

    def set_rig(self, rig: dict) -> None:
        self.rig = dict(rig or {})

    def _discover_rig(self) -> None:
        count = ctypes.c_int(); ids = self._sdl.SDL_GetJoysticks(ctypes.byref(count)); seen = set()
        try:
            for index in range(count.value):
                instance_id = int(ids[index])
                if self._sdl.SDL_IsGamepad(instance_id): continue
                raw_name = self._sdl.SDL_GetJoystickNameForID(instance_id)
                name = raw_name.decode("utf-8", "replace") if raw_name else "Raw joystick"
                probe = self._sdl.SDL_OpenJoystick(instance_id)
                raw_serial = self._sdl.SDL_GetJoystickSerial(probe) if probe else None
                serial = raw_serial.decode("utf-8", "replace") if raw_serial else None
                key = f"joystick:{serial or name}"; seen.add(key)
                if key not in self._rig_handles and probe:
                    self._rig_handles[key] = probe; probe = None; self._rig_opened[key] = perf_counter()
                    for rest_key in [k for k in self._rig_rest if k[0] == key]: self._rig_rest.pop(rest_key)
                if probe: self._sdl.SDL_CloseJoystick(probe)
                handle = self._rig_handles.get(key)
                if handle: self.rig_catalog[key] = {"key": key, "name": name,
                    "axes": self._sdl.SDL_GetNumJoystickAxes(handle), "buttons": self._sdl.SDL_GetNumJoystickButtons(handle)}
        finally:
            if ids: self._sdl.SDL_free(ids)
        for key in set(self._rig_handles) - seen:
            self._sdl.SDL_CloseJoystick(self._rig_handles.pop(key)); self.rig_catalog.pop(key, None)
            self._rig_opened.pop(key, None)

    # SDL gamepad button indices behind the fixed GAMEPAD_RIG_BUTTONS layout, and the D-pad bits folded
    # into hat 0 with the same up=1/right=2/down=4/left=8 masks a raw joystick hat uses.
    GAMEPAD_BUTTON_INDEX = {name: index for index, name in GAMEPAD_BUTTONS.items()}
    _RIG_PAD_BUTTONS = tuple(map(GAMEPAD_BUTTON_INDEX.__getitem__, GAMEPAD_RIG_BUTTONS))
    _RIG_PAD_HAT = tuple(zip(map(GAMEPAD_BUTTON_INDEX.__getitem__, ("dpad_up", "dpad_right", "dpad_down", "dpad_left")), (1, 2, 4, 8)))

    def _read_rig_gamepad(self, key: str, pad) -> RawRigDevice:
        axis = self._sdl.SDL_GetGamepadAxis
        sticks = (int(axis(pad, self.AXIS_LEFT_X)), -int(axis(pad, self.AXIS_LEFT_Y)),
                  int(axis(pad, self.AXIS_RIGHT_X)), -int(axis(pad, self.AXIS_RIGHT_Y)))
        triggers = (int(axis(pad, self.AXIS_LEFT_TRIGGER)), int(axis(pad, self.AXIS_RIGHT_TRIGGER)))
        hat = 0
        for index, mask in self._RIG_PAD_HAT:
            if self._sdl.SDL_GetGamepadButton(pad, index): hat |= mask
        return RawRigDevice(key, self.rig_catalog.get(key, {}).get("name", "Gamepad"),
            tuple(min(32767, value) for value in sticks + triggers),  # -(-32768) would overflow int16
            tuple(bool(self._sdl.SDL_GetGamepadButton(pad, index)) for index in self._RIG_PAD_BUTTONS), (hat,))

    def _emit_rig(self) -> None:
        raw = []
        for key, handle in self._rig_handles.items():
            if not self._sdl.SDL_JoystickConnected(handle): continue
            info = self.rig_catalog[key]
            raw.append(RawRigDevice(key, info["name"],
                tuple(int(self._sdl.SDL_GetJoystickAxis(handle, i)) for i in range(info["axes"])),
                tuple(bool(self._sdl.SDL_GetJoystickButton(handle, i)) for i in range(info["buttons"])),
                tuple(int(self._sdl.SDL_GetJoystickHat(handle, i)) for i in range(self._sdl.SDL_GetNumJoystickHats(handle)))))
        for key, pad in self._rig_pads.items():
            if self._sdl.SDL_GamepadConnected(pad): raw.append(self._read_rig_gamepad(key, pad))
        if "enabled" in self.rig:
            config = self.rig
        else:
            now = perf_counter()
            for device in raw:
                opened = self._rig_opened.get(device.key)
                if opened is not None and now - opened >= 1.0:
                    for axis, value in enumerate(device.axes):
                        # 0 is SDL's placeholder until the first report (these pedals report ~1/s), so wait for a
                        # real value; an axis that genuinely rests at 0 is accepted after 3 s.
                        if value != 0 or now - opened >= 3.0:
                            self._rig_rest.setdefault((device.key, axis), value)
            config = auto_rig_config(raw, self._rig_rest)
        if config.get("enabled") and self._callback:
            sample = combine_rig(raw, config, self._sequence)
            self._callback(sample); self._sequence += 1; self._rig_active = sample.connected
        elif self._rig_active and self._callback:
            self._callback(SensorSample(hand=Hand.CONTROLLER, connected=False)); self._rig_active = False
