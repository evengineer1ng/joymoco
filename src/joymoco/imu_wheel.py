"""Joy-Con steering wheel (imu_wheel mapping): hold the gate button and the wheel angle steers Xbox left-stick X.

Steering is an *angle*, not a rate, so gyro alone would drift while you hold a turn. Gravity is the absolute
reference: with the wheel facing the screen, turning it rotates gravity about the wheel axis in each Joy-Con's own
frame, so "level" is always straight ahead (wheel_calibration.wheel_angle). Gyro, integrated about the measured
wheel axis, keeps fast turns crisp; each reading is blended toward the gravity angle so any drift bleeds away.
A wheel is rigid, so with both hands calibrated their angles are averaged.

Engaging starts from the gravity angle (absolute, no recentering); releasing the gate hands left-stick X straight
back to whatever else drives it (the Joy-Con stick, the rig).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from .model import SensorSample
from .wheel_calibration import wheel_angle

DEFAULTS = {"full_lock_deg": 90.0, "deadzone_deg": 1.5, "response_curve": 1.0, "gravity_blend": 0.05}


def setting(source: dict, key: str):
    return source.get(key, DEFAULTS[key])


@dataclass
class WheelHand:
    angle: float | None = None
    last_ts: int | None = None


@dataclass
class WheelState:
    hands: dict[str, WheelHand] = field(default_factory=dict)
    active: bool = False
    angle: float = 0.0   # combined steering angle, ° (+ = right), for the GUI
    output: float = 0.0  # left-stick X sent


def update_hand(sample: SensorSample, config: dict, track: WheelHand, blend: float) -> None:
    """Fold one reading into a hand's wheel angle (once per reading)."""
    if sample.timestamp_ns == track.last_ts: return
    dt = 0.0 if track.last_ts is None else max(0.0, min(0.05, (sample.timestamp_ns - track.last_ts) / 1e9))
    track.last_ts = sample.timestamp_ns
    axis, level = config["axis"], config["level"]
    bias = config.get("bias", [0.0, 0.0, 0.0])
    a = sample.acceleration_g
    accel = [a.x, a.y, a.z]
    gravity_angle = wheel_angle(accel, level, axis) if math.sqrt(sum(c * c for c in accel)) > 0.1 else None
    g = sample.gyro_dps
    rate = (g.x - bias[0]) * axis[0] + (g.y - bias[1]) * axis[1] + (g.z - bias[2]) * axis[2]
    if track.angle is None:
        track.angle = gravity_angle if gravity_angle is not None else 0.0
        return
    track.angle += rate * dt
    if gravity_angle is not None:
        # Blend along the shortest way round, so ±180° never yanks the wheel the long way.
        error = (gravity_angle - track.angle + 180.0) % 360.0 - 180.0
        track.angle += blend * error


def steering_value(angle: float, source: dict) -> float:
    full = max(5.0, float(setting(source, "full_lock_deg")))
    deadzone = max(0.0, min(full - 1.0, float(setting(source, "deadzone_deg"))))
    magnitude = abs(angle)
    if magnitude <= deadzone: return 0.0
    normalized = min(1.0, (magnitude - deadzone) / (full - deadzone))
    return math.copysign(normalized ** max(0.1, float(setting(source, "response_curve"))), angle)
