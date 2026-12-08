import ctypes
import json
import math
import struct

from joymoco.devices import SdlJoyConService
from joymoco.model import Hand, SensorSample, Vector3
from joymoco.takes import (FORMAT, SDL_EVENT_GAMEPAD_SENSOR_UPDATE, SDL_EVENT_SIZE, SENSOR_ACCEL, SENSOR_GYRO,
                           RawSensorReading, TakeLibrary, TakeRecorder, TakeSettings, analyze, build_take,
                           parse_sdl_sensor_event, sdl_units)

MS = 1_000_000


def sdl_event(kind, timestamp, which, sensor, data, sensor_timestamp):
    raw = struct.pack("<IIQIi3f4xQ", kind, 0, timestamp, which, sensor, *data, sensor_timestamp)
    return raw + bytes(SDL_EVENT_SIZE - len(raw))


def test_sdl_sensor_event_layout_matches_sdl3_struct():
    # SDL_GamepadSensorEvent: type, reserved, Uint64 timestamp, which, sensor, float data[3], Uint64 sensor_timestamp
    raw = sdl_event(SDL_EVENT_GAMEPAD_SENSOR_UPDATE, 123456789, 7, SENSOR_GYRO, (1.0, -2.0, 0.5), 987654321)
    assert struct.calcsize("<IIQIi3f4xQ") == 48   # sensor_timestamp sits 8-byte aligned at offset 40
    timestamp, which, sensor, data, hw = parse_sdl_sensor_event(raw)
    assert (timestamp, which, sensor, hw) == (123456789, 7, SENSOR_GYRO, 987654321)
    assert data == (1.0, -2.0, 0.5)
    assert parse_sdl_sensor_event(sdl_event(0x650, 1, 7, 0, (0, 0, 0), 0)) is None   # axis motion: not a sensor event


def test_sdl_units_convert_to_degrees_and_g():
    gx, _, _ = sdl_units(SENSOR_GYRO, (math.pi, 0, 0))
    ax, _, _ = sdl_units(SENSOR_ACCEL, (9.80665, 0, 0))
    assert abs(gx - 180) < 1e-9 and abs(ax - 1) < 1e-9


def reading(ns, gx=0.0, hand="right", sensor=SENSOR_GYRO, hw=None):
    return RawSensorReading(hand, sensor, ns, ns + 5 if hw is None else hw, gx, 0.0, 0.0)


def polled(ns, buttons=(), hand=Hand.RIGHT):
    return SensorSample(hand=hand, timestamp_ns=ns, buttons=frozenset(buttons))


def feed_until(recorder, end_ms, held=(0, 0), hand="right"):
    """5 ms raw reports and 5 ms polls; the trigger button held between held[0] and held[1] ms."""
    for t in range(0, end_ms, 5):
        ns = 10_000 * MS + t * MS
        recorder.feed(reading(ns, gx=float(t), hand=hand))
        recorder.feed_sample(polled(ns, ("zl",) if held[0] <= t < held[1] else ()))
    return 10_000 * MS + end_ms * MS


def test_hold_take_keeps_the_pre_roll_and_the_post_roll():
    rec = TakeRecorder(TakeSettings(mode="hold", trigger_button="zl", pre_roll_s=.5, post_roll_s=.25))
    rec.arm(0)
    assert rec.state == "waiting"
    now = feed_until(rec, 3000, held=(1000, 2000))
    assert rec.state == "recording"
    take = rec.tick(now)
    assert take and rec.state == "idle"
    times = [r.host_ns for r in take["raw"]]
    start = 10_000 * MS
    assert min(times) == start + 500 * MS                     # 0.5 s before the button went down at 1.0 s
    assert max(times) <= start + 2250 * MS                     # 0.25 s after it was released at 2.0 s
    assert take["markers"]["trigger_down_ns"] == start + 1000 * MS
    assert take["markers"]["trigger_up_ns"] == start + 2000 * MS
    assert rec.tick(now + MS) is None                           # handed out once


def test_hold_take_ignores_other_controllers_and_respects_the_max_length():
    rec = TakeRecorder(TakeSettings(mode="hold", max_s=1.0, pre_roll_s=0))
    rec.arm(0)
    for t in range(0, 3000, 5):
        ns = t * MS
        rec.feed(reading(ns, hand="left"))
        rec.feed(reading(ns, hand="right"))
        rec.feed_sample(polled(ns, ("zl",)))
        done = rec.tick(ns)
        if done: break
    assert done and {r.hand for r in done["raw"]} == {"right"}
    span = (max(r.host_ns for r in done["raw"]) - min(r.host_ns for r in done["raw"])) / 1e9
    assert 0.95 <= span <= 1.0


def test_timed_take_counts_down_then_records_the_duration():
    rec = TakeRecorder(TakeSettings(mode="timed", duration_s=1.0, countdown_s=2.0, pre_roll_s=0))
    rec.arm(0)
    assert rec.state == "countdown" and abs(rec.countdown_left(500 * MS) - 1.5) < 1e-9
    done = None
    for t in range(0, 4000, 5):
        rec.feed(reading(t * MS))
        done = rec.tick(t * MS) or done
    assert done
    times = [r.host_ns for r in done["raw"]]
    assert min(times) >= 2000 * MS and max(times) <= 3000 * MS


def test_cancel_and_stop():
    rec = TakeRecorder(TakeSettings(mode="hold"))
    rec.arm(0); rec.cancel()
    assert rec.state == "idle"
    rec.arm(0)
    rec.feed_sample(polled(10 * MS, ("zl",)))
    assert rec.state == "recording"
    rec.stop(20 * MS)
    assert rec.tick(20 * MS) is not None and rec.state == "idle"


def make_take(rate_hz=200, seconds=1.0, peak=900.0, flat=0, gap_at=None):
    raw, dt = [], int(1e9 / rate_hz)
    n = int(seconds * rate_hz)
    for i in range(n):
        if gap_at is not None and gap_at <= i < gap_at + 3: continue      # three reports missing
        ns = 1_000 * MS + i * dt
        gx = peak * math.sin(math.pi * i / n)
        if flat and abs(i - n // 2) < flat: gx = 2000.0
        raw.append(RawSensorReading("right", SENSOR_GYRO, ns, 50_000 * MS + i * dt, gx, -0.3 * gx, 5.0))
        raw.append(RawSensorReading("right", SENSOR_ACCEL, ns, 50_000 * MS + i * dt, 0.0, 0.0, 1.0))
    polls = [polled(1_000 * MS + i * 5 * MS, ("zl",)) for i in range(int(seconds * 200))]
    rec = {"raw": raw, "polled": polls, "markers": {"start_ns": 1_000 * MS, "trigger_down_ns": 1_000 * MS,
                                                   "trigger_up_ns": None, "end_ns": 1_000 * MS + int(seconds * 1e9)}}
    return build_take(rec, label="Drive 1", category="drive", profile="beamnggolf")


def test_build_take_is_columnar_and_relative_to_the_start():
    take = make_take()
    assert take["format"] == FORMAT and take["category"] == "drive"
    gyro = take["imu"]["right"]["gyro_dps"]
    assert gyro["t_ms"][0] == 0 and gyro["hw_ms"][0] == 0 and len(gyro["x"]) == 200
    assert take["polled"]["right"]["buttons"][0] == ["zl"]
    json.dumps(take)   # serialisable


def test_analyze_reports_rate_peak_axis_and_gaps():
    stats = make_take(rate_hz=200, peak=900, gap_at=50)["stats"]["right"]
    assert stats["clock"] == "device"
    assert abs(stats["rate_hz"] - 200) < 1
    assert stats["gaps"] == 1
    assert stats["gyro_dominant_axis"] == "x" and abs(stats["gyro_peak_dps"]["x"] - 900) < 1
    assert abs(stats["accel_rest_g"] - 1.0) < 1e-9
    assert stats["gyro_flat_tops"] == {}


def test_analyze_flags_a_flat_topped_gyro():
    stats = make_take(flat=4)["stats"]["right"]
    assert stats["gyro_flat_tops"]["x"]["samples"] >= 3


def test_library_round_trip(tmp_path):
    lib = TakeLibrary(tmp_path)
    take = make_take()
    path = lib.save(take)
    assert path.parent.name == "drive" and path.parent.parent.name == "beamnggolf"
    second = lib.save(take)
    assert second != path                                   # same second, same label: no overwrite
    entries = lib.list("beamnggolf")
    assert len(entries) == 2 and entries[0]["stats"]["right"]["samples"] == 200
    lib.update(path, category="half wedge", notes="choked down")
    assert lib.load(path)["notes"] == "choked down"
    lib.delete(path)
    assert len(lib.list("beamnggolf")) == 1


class FakeSdl:
    """Just enough SDL for _drain_events: a queue of raw events handed out by SDL_PeepEvents."""
    def __init__(self, events): self.events, self.calls = list(events), 0
    def SDL_GetTicksNS(self): return 5_000 * MS
    def SDL_PeepEvents(self, buffer, count, action, first, last):
        self.calls += 1
        batch, self.events = self.events[:count], self.events[count:]
        ctypes.memmove(buffer, b"".join(batch), len(batch) * SDL_EVENT_SIZE) if batch else None
        return len(batch)


def test_device_service_drains_every_event_and_forwards_sensor_reports():
    service = SdlJoyConService()
    service._ids = {Hand.RIGHT: 7}
    events = [sdl_event(SDL_EVENT_GAMEPAD_SENSOR_UPDATE, 4_000 * MS + i, 7, SENSOR_GYRO, (math.pi, 0, 0), 900 + i)
              for i in range(100)]
    events += [sdl_event(0x650, 1, 7, 0, (0, 0, 0), 0)]                                   # not a sensor event
    events += [sdl_event(SDL_EVENT_GAMEPAD_SENSOR_UPDATE, 1, 99, SENSOR_GYRO, (0, 0, 0), 0)]  # unassigned pad
    service._sdl = FakeSdl(events)
    got = []
    service.raw_listener = got.append
    service._drain_events()
    assert len(got) == 100 and service._sdl.events == []
    assert got[0].hand == "right" and abs(got[0].x - 180) < 1e-4 and got[0].hw_ns == 900
    assert service.raw_status == {"events": 102, "sensor": 101, "matched": 100, "unmatched": 1}
    # host time: SDL ticks moved onto perf_counter_ns (offset = perf_counter_ns() - SDL ticks)
    assert got[1].host_ns - got[0].host_ns == 1


def test_device_service_drains_even_without_a_listener():
    service = SdlJoyConService(); service._ids = {Hand.RIGHT: 7}
    service._sdl = FakeSdl([sdl_event(SDL_EVENT_GAMEPAD_SENSOR_UPDATE, 1, 7, SENSOR_GYRO, (0, 0, 0), 0)] * 10)
    service._drain_events()
    assert service._sdl.events == [] and service.raw_status["matched"] == 10


def test_repeated_reports_are_not_saturation():
    raw = []
    for i in range(100):
        hw = 50_000 * MS + (i // 2) * 5 * MS          # every report delivered twice
        gx = 900.0 * math.sin(math.pi * (i // 2) / 50)
        raw.append(RawSensorReading("right", SENSOR_GYRO, 1_000 * MS + i * 2 * MS, hw, gx, 0.0, 0.0))
    take = build_take({"raw": raw, "polled": [], "markers": {"start_ns": 1_000 * MS, "end_ns": 1_200 * MS}},
                      label="x", category="drive")
    stats = take["stats"]["right"]
    assert stats["repeated_reports"] == 50 and stats["gyro_flat_tops"] == {}
