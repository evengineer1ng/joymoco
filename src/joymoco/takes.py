"""Raw motion takes: every IMU reading a controller delivers, with its timestamps, saved for analysis.

Gestures keep only a trigger threshold. A raw take keeps everything: each gyro and accelerometer report SDL
delivers (not the latest-value polling the mapper uses), the device's own sensor timestamp, and the mapper's
polled samples (buttons, sticks, triggers) alongside, so swings can be studied and replayed offline.

Pure Python (no Tk, no SDL): the Take Lab tab and the SDL service feed it, the tests drive it directly.
"""
from __future__ import annotations

import json
import math
import os
import re
import struct
import threading
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from statistics import median

from .model import SensorSample

FORMAT, VERSION = "joymoco.rawtake", 1
SENSOR_ACCEL, SENSOR_GYRO = 1, 2
STANDARD_GRAVITY = 9.80665

# SDL3 (SDL_events.h): SDL_EVENT_GAMEPAD_SENSOR_UPDATE and the SDL_GamepadSensorEvent layout
#   Uint32 type; Uint32 reserved; Uint64 timestamp (ns, SDL_GetTicksNS); SDL_JoystickID which; Sint32 sensor;
#   float data[3]; (4 bytes padding) Uint64 sensor_timestamp (ns, the device's clock, 0 if it has none)
SDL_EVENT_GAMEPAD_SENSOR_UPDATE = 0x659
SDL_EVENT_SIZE = 128
_SENSOR_EVENT = struct.Struct("<IIQIi3f4xQ")


@dataclass(frozen=True, slots=True)
class RawSensorReading:
    """One sensor report. host_ns is on the perf_counter_ns clock (the same as SensorSample.timestamp_ns);
    hw_ns is the controller's own sample clock when it has one (0 otherwise)."""
    hand: str
    sensor: int          # SENSOR_GYRO or SENSOR_ACCEL
    host_ns: int
    hw_ns: int
    x: float             # gyro: deg/s, accel: g
    y: float
    z: float


def parse_sdl_sensor_event(raw: bytes) -> tuple[int, int, int, tuple[float, float, float], int] | None:
    """(timestamp_ns, which, sensor, data, sensor_timestamp_ns) from a raw SDL_Event, or None if it is not a
    gamepad sensor event."""
    if len(raw) < _SENSOR_EVENT.size: return None
    kind, _, timestamp, which, sensor, x, y, z, sensor_timestamp = _SENSOR_EVENT.unpack_from(raw)
    if kind != SDL_EVENT_GAMEPAD_SENSOR_UPDATE: return None
    return timestamp, which, sensor, (x, y, z), sensor_timestamp


def sdl_units(sensor: int, data: tuple[float, float, float]) -> tuple[float, float, float]:
    """SDL reports rad/s and m/s^2; JoyMoCo works in deg/s and g."""
    factor = 180 / math.pi if sensor == SENSOR_GYRO else 1 / STANDARD_GRAVITY
    return data[0] * factor, data[1] * factor, data[2] * factor


# ------------------------------------------------------------------------------------------------------------
# Recording


@dataclass(slots=True)
class TakeSettings:
    controllers: tuple[str, ...] = ("right",)
    mode: str = "hold"               # "hold": while a controller button is held; "timed": a fixed duration
    trigger_controller: str = "right"
    trigger_button: str = "zl"
    duration_s: float = 4.0          # timed takes
    countdown_s: float = 3.0         # timed takes started from the UI
    pre_roll_s: float = 1.0          # kept from before the start (the stillness at address)
    post_roll_s: float = 0.75        # kept after the trigger is released
    max_s: float = 12.0              # a hold take never runs longer than this


class TakeRecorder:
    """Keeps a rolling window of everything that arrives and cuts takes out of it.

    Thread-safe: feed()/feed_sample() are called on the SDL thread; tick(), arm(), cancel() and the state on
    the Tk thread. A finished take is handed out by tick() exactly once."""

    WINDOW_S = 4.0

    def __init__(self, settings: TakeSettings | None = None) -> None:
        self.settings = settings or TakeSettings()
        self._lock = threading.Lock()
        self._raw: deque[RawSensorReading] = deque()
        self._polled: deque[SensorSample] = deque()
        self.state = "idle"            # idle | waiting (armed, hold mode) | countdown | recording
        self._start_ns = self._trigger_down_ns = self._trigger_up_ns = 0
        self._countdown_until_ns = self._stop_at_ns = 0
        self._taken_raw: list[RawSensorReading] = []
        self._taken_polled: list[SensorSample] = []
        self._finished: dict | None = None
        self._latest_ns = 0
        self.raw_seen = 0

    # -- feeding (SDL thread) ------------------------------------------------------------------------------

    def feed(self, reading: RawSensorReading) -> None:
        with self._lock:
            self.raw_seen += 1
            self._raw.append(reading)
            if self.state == "recording" and reading.hand in self.settings.controllers:
                self._taken_raw.append(reading)
            self._trim(reading.host_ns)

    def feed_sample(self, sample: SensorSample) -> None:
        if not sample.connected: return
        with self._lock:
            self._latest_ns = max(self._latest_ns, sample.timestamp_ns)
            self._polled.append(sample)
            if self.state == "recording" and sample.hand.value in self.settings.controllers:
                self._taken_polled.append(sample)
            self._trim(sample.timestamp_ns)
            s = self.settings
            if s.mode != "hold" or sample.hand.value != s.trigger_controller: return
            held = s.trigger_button in sample.buttons
            if self.state == "waiting" and held:
                self._begin(sample.timestamp_ns); self._trigger_down_ns = sample.timestamp_ns
            elif self.state == "recording" and not held and not self._trigger_up_ns and self._trigger_down_ns:
                self._trigger_up_ns = sample.timestamp_ns
                self._stop_at_ns = sample.timestamp_ns + int(s.post_roll_s * 1e9)

    def _trim(self, now_ns: int) -> None:
        horizon = now_ns - int(self.WINDOW_S * 1e9)
        while self._raw and self._raw[0].host_ns < horizon: self._raw.popleft()
        while self._polled and self._polled[0].timestamp_ns < horizon: self._polled.popleft()

    # -- control (Tk thread) -------------------------------------------------------------------------------

    def arm(self, now_ns: int, countdown: bool = True) -> None:
        """Hold mode: wait for the trigger button. Timed mode: count down (or start now), then record."""
        with self._lock:
            if self.state != "idle": return
            if self.settings.mode == "hold":
                self.state = "waiting"
            elif countdown and self.settings.countdown_s > 0:
                self.state, self._countdown_until_ns = "countdown", now_ns + int(self.settings.countdown_s * 1e9)
            else:
                self._begin(now_ns)

    def cancel(self) -> None:
        with self._lock: self._reset()

    def stop(self, now_ns: int) -> None:
        """End a recording now (the Stop button)."""
        with self._lock:
            if self.state == "recording": self._stop_at_ns = min(self._stop_at_ns or now_ns, now_ns)
            elif self.state in {"waiting", "countdown"}: self._reset()

    def _begin(self, now_ns: int) -> None:
        s = self.settings
        self.state, self._start_ns = "recording", now_ns
        self._trigger_down_ns = self._trigger_up_ns = 0
        pre = now_ns - int(s.pre_roll_s * 1e9)
        self._taken_raw = [r for r in self._raw if r.host_ns >= pre and r.hand in s.controllers]
        self._taken_polled = [p for p in self._polled if p.timestamp_ns >= pre and p.hand.value in s.controllers]
        self._stop_at_ns = now_ns + int((s.duration_s if s.mode == "timed" else s.max_s) * 1e9)

    def _reset(self) -> None:
        self.state = "idle"
        self._taken_raw, self._taken_polled = [], []
        self._start_ns = self._trigger_down_ns = self._trigger_up_ns = self._countdown_until_ns = self._stop_at_ns = 0

    def tick(self, now_ns: int) -> dict | None:
        """Advance countdown/stop timing. Returns a finished take's recording (see build_take) once."""
        with self._lock:
            if self.state == "countdown" and now_ns >= self._countdown_until_ns: self._begin(now_ns)
            if self.state == "recording" and now_ns >= self._stop_at_ns:
                end = self._stop_at_ns
                self._finished = {
                    "raw": [r for r in self._taken_raw if r.host_ns <= end],
                    "polled": [p for p in self._taken_polled if p.timestamp_ns <= end],
                    "markers": {"start_ns": self._start_ns, "trigger_down_ns": self._trigger_down_ns or None,
                                "trigger_up_ns": self._trigger_up_ns or None, "end_ns": end},
                    "settings": {"mode": self.settings.mode, "controllers": list(self.settings.controllers),
                                 "trigger": f"{self.settings.trigger_controller}:{self.settings.trigger_button}"
                                 if self.settings.mode == "hold" else None,
                                 "pre_roll_s": self.settings.pre_roll_s, "post_roll_s": self.settings.post_roll_s},
                }
                self._reset()
            done, self._finished = self._finished, None
            return done

    def countdown_left(self, now_ns: int) -> float:
        return max(0.0, (self._countdown_until_ns - now_ns) / 1e9) if self.state == "countdown" else 0.0

    def recording_for(self, now_ns: int) -> float:
        return max(0.0, (now_ns - self._start_ns) / 1e9) if self.state == "recording" else 0.0

    def recent(self, hand: str, seconds: float = 3.0) -> list[RawSensorReading]:
        """Live view: the last few seconds of raw readings from one controller."""
        with self._lock:
            if not self._raw: return []
            horizon = self._raw[-1].host_ns - int(seconds * 1e9)
            return [r for r in self._raw if r.hand == hand and r.host_ns >= horizon]


# ------------------------------------------------------------------------------------------------------------
# Take documents


def build_take(recording: dict, *, label: str, category: str, notes: str = "", profile: str = "",
               controllers: dict | None = None, calibration: dict | None = None, source: str = "sdl-sensor-events",
               created: datetime | None = None) -> dict:
    """The saved document: column arrays per controller and sensor, times relative to the take's start."""
    markers = recording["markers"]
    raw: list[RawSensorReading] = recording["raw"]
    polled: list[SensorSample] = recording["polled"]
    first = min([r.host_ns for r in raw] + [p.timestamp_ns for p in polled] + [markers["start_ns"]])

    def rel(ns): return None if ns is None else round((ns - first) / 1e6, 3)   # ms

    imu: dict[str, dict] = {}
    for hand in sorted({r.hand for r in raw}):
        streams = {}
        for name, kind in (("gyro_dps", SENSOR_GYRO), ("accel_g", SENSOR_ACCEL)):
            rows = [r for r in raw if r.hand == hand and r.sensor == kind]
            hw0 = next((r.hw_ns for r in rows if r.hw_ns), 0)
            streams[name] = {
                "t_ms": [rel(r.host_ns) for r in rows],
                "hw_ms": [round((r.hw_ns - hw0) / 1e6, 3) if r.hw_ns else None for r in rows] if hw0 else None,
                "x": [round(r.x, 4) for r in rows], "y": [round(r.y, 4) for r in rows], "z": [round(r.z, 4) for r in rows],
            }
        imu[hand] = streams
    poll: dict[str, dict] = {}
    for hand in sorted({p.hand.value for p in polled}):
        rows = [p for p in polled if p.hand.value == hand]
        poll[hand] = {
            "t_ms": [rel(p.timestamp_ns) for p in rows],
            "buttons": [sorted(p.buttons) for p in rows],
            "stick": [[round(p.stick_x, 4), round(p.stick_y, 4)] for p in rows],
            "triggers": [[round(p.trigger_left, 3), round(p.trigger_right, 3)] for p in rows],
            "gyro_dps": [[round(p.gyro_dps.x, 3), round(p.gyro_dps.y, 3), round(p.gyro_dps.z, 3)] for p in rows],
            "accel_g": [[round(p.acceleration_g.x, 4), round(p.acceleration_g.y, 4), round(p.acceleration_g.z, 4)] for p in rows],
        }
    take = {
        "format": FORMAT, "version": VERSION,
        "created": (created or datetime.now().astimezone()).isoformat(timespec="seconds"),
        "label": label, "category": category, "notes": notes, "profile": profile,
        "source": source, "recording": recording.get("settings", {}),
        "controllers": controllers or {}, "calibration": calibration or {},
        "markers_ms": {key.replace("_ns", ""): rel(value) for key, value in markers.items()},
        "imu": imu, "polled": poll,
    }
    take["stats"] = analyze(take)
    return take


def _series(take: dict, hand: str, name: str):
    stream = take.get("imu", {}).get(hand, {}).get(name)
    if not stream or not stream["x"]: return None
    return stream


def analyze(take: dict) -> dict:
    """Rates, gaps, peaks, the dominant gyro axis and signs of saturation for each controller."""
    out = {}
    for hand in take.get("imu", {}):
        gyro, accel = _series(take, hand, "gyro_dps"), _series(take, hand, "accel_g")
        info: dict = {}
        if gyro:
            times = gyro["hw_ms"] if gyro.get("hw_ms") and all(v is not None for v in gyro["hw_ms"]) else gyro["t_ms"]
            info["clock"] = "device" if times is gyro.get("hw_ms") else "host"
            steps = [b - a for a, b in zip(times, times[1:]) if b is not None and a is not None]
            positive = [d for d in steps if d > 0]
            if positive:
                dt = median(positive)
                info["rate_hz"] = round(1000 / dt, 1)
                info["dt_ms_median"] = round(dt, 3)
                info["dt_ms_max"] = round(max(positive), 3)
                info["gaps"] = sum(1 for d in positive if d > 2.5 * dt)
            info["duplicate_times"] = sum(1 for d in steps if d == 0)
            info["samples"] = len(gyro["x"])
            info["duration_ms"] = round(times[-1] - times[0], 1) if len(times) > 1 else 0.0
            peaks = {axis: max(gyro[axis], key=abs) for axis in "xyz"}
            info["gyro_peak_dps"] = {axis: round(value, 1) for axis, value in peaks.items()}
            info["gyro_dominant_axis"] = max(peaks, key=lambda a: abs(peaks[a]))
            mags = [math.sqrt(x * x + y * y + z * z) for x, y, z in zip(gyro["x"], gyro["y"], gyro["z"])]
            info["gyro_peak_magnitude_dps"] = round(max(mags), 1)
            info["gyro_peak_at_ms"] = gyro["t_ms"][mags.index(max(mags))]
            info["gyro_flat_tops"] = _flat_tops(gyro)
            # the same report delivered twice (same device time, same values): a bridge resending, not motion
            hw = gyro.get("hw_ms") or [None] * len(gyro["x"])
            info["repeated_reports"] = sum(1 for i in range(1, len(gyro["x"])) if hw[i] is not None and hw[i] == hw[i - 1]
                                           and (gyro["x"][i], gyro["y"][i], gyro["z"][i]) == (gyro["x"][i - 1], gyro["y"][i - 1], gyro["z"][i - 1]))
        if accel:
            mags = [math.sqrt(x * x + y * y + z * z) for x, y, z in zip(accel["x"], accel["y"], accel["z"])]
            info["accel_samples"] = len(mags)
            info["accel_peak_g"] = round(max(mags), 3)
            still = mags[: max(5, len(mags) // 10)]
            info["accel_rest_g"] = round(median(still), 4)
        out[hand] = info
    return out


def _flat_tops(gyro: dict, min_dps: float = 500.0, run: int = 3) -> dict:
    """Runs of >= run identical large readings on an axis, from distinct reports (a repeated report with the
    same device time is not counted): what a sensor at the end of its range looks like."""
    found = {}
    hw = gyro.get("hw_ms") or [None] * len(gyro["x"])
    for axis in "xyz":
        values, count, longest, level = gyro[axis], 1, 1, 0.0
        for i in range(1, len(values)):
            a, b = values[i - 1], values[i]
            if hw[i] is not None and hw[i] == hw[i - 1]: continue
            if abs(b) >= min_dps and b == a:
                count += 1
                if count > longest: longest, level = count, b
            else:
                count = 1
        if longest >= run: found[axis] = {"samples": longest, "dps": level}
    return found


# ------------------------------------------------------------------------------------------------------------
# Library on disk


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "take"


class TakeLibrary:
    """takes/<profile>/<category>/<yyyymmdd-hhmmss>-<label>.json"""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def folder(self, profile: str) -> Path:
        return self.root / _slug(profile or "default")

    def save(self, take: dict) -> Path:
        stamp = datetime.fromisoformat(take["created"]).strftime("%Y%m%d-%H%M%S")
        folder = self.folder(take.get("profile", "")) / _slug(take.get("category", "uncategorized"))
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{stamp}-{_slug(take.get('label', 'take'))}.json"
        n = 2
        while path.exists():
            path = folder / f"{stamp}-{_slug(take.get('label', 'take'))}-{n}.json"; n += 1
        tmp = path.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as handle: json.dump(take, handle, separators=(",", ":"))
        os.replace(tmp, path)
        return path

    def list(self, profile: str) -> list[dict]:
        """Summaries (no sample arrays), newest first."""
        entries = []
        folder = self.folder(profile)
        if not folder.exists(): return entries
        for path in folder.rglob("*.json"):
            try: take = self.load(path)
            except (OSError, ValueError): continue
            entries.append({"path": path, "label": take.get("label", path.stem), "category": take.get("category", ""),
                            "created": take.get("created", ""), "notes": take.get("notes", ""),
                            "stats": take.get("stats", {})})
        entries.sort(key=lambda e: e["created"], reverse=True)
        return entries

    @staticmethod
    def load(path: Path) -> dict:
        with open(path, encoding="utf-8") as handle: take = json.load(handle)
        if take.get("format") != FORMAT: raise ValueError(f"{path.name} is not a JoyMoCo raw take")
        if int(take.get("version", 0)) > VERSION: raise ValueError(f"{path.name} is from a newer JoyMoCo")
        return take

    @staticmethod
    def update(path: Path, **fields) -> dict:
        take = TakeLibrary.load(path)
        take.update(fields)
        tmp = Path(path).with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as handle: json.dump(take, handle, separators=(",", ":"))
        os.replace(tmp, path)
        return take

    @staticmethod
    def delete(path: Path) -> None:
        Path(path).unlink(missing_ok=True)
