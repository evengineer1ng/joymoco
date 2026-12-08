from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from time import perf_counter_ns


class Hand(StrEnum):
    LEFT = "left"
    RIGHT = "right"
    PRIMARY = "primary"
    LEFT_LEG = "left_leg"
    RIGHT_LEG = "right_leg"
    CONTROLLER = "controller"


@dataclass(frozen=True, slots=True)
class Vector3:
    x: float = 0.0
    y: float = 0.0
    z: float = 0.0

    def minus(self, other: "Vector3") -> "Vector3":
        return Vector3(self.x - other.x, self.y - other.y, self.z - other.z)

    def scaled(self, factor: float) -> "Vector3":
        return Vector3(self.x * factor, self.y * factor, self.z * factor)

    def axis(self, name: str) -> float:
        return {"x": self.x, "y": self.y, "z": self.z}[name]


@dataclass(frozen=True, slots=True)
class SensorSample:
    hand: Hand
    timestamp_ns: int = field(default_factory=perf_counter_ns)
    sequence: int = 0
    buttons: frozenset[str] = frozenset()
    stick_x: float = 0.0
    stick_y: float = 0.0
    stick2_x: float = 0.0
    stick2_y: float = 0.0
    trigger_left: float = 0.0
    trigger_right: float = 0.0
    gyro_dps: Vector3 = Vector3()
    acceleration_g: Vector3 = Vector3()
    orientation_deg: Vector3 = Vector3()
    battery_percent: int | None = None
    connected: bool = True


@dataclass(slots=True)
class VirtualState:
    buttons: set[str] = field(default_factory=set)
    left_stick: tuple[float, float] = (0.0, 0.0)
    right_stick: tuple[float, float] = (0.0, 0.0)
    left_trigger: float = 0.0
    right_trigger: float = 0.0

    def reset(self) -> None:
        self.buttons.clear()
        self.left_stick = self.right_stick = (0.0, 0.0)
        self.left_trigger = self.right_trigger = 0.0
