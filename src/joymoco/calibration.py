from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from .model import Hand, SensorSample, Vector3


@dataclass(slots=True)
class Calibration:
    gyro_bias: Vector3 = Vector3()
    neutral_orientation: Vector3 = Vector3()


class SensorCalibrationService:
    def __init__(self) -> None:
        self.values = {hand: Calibration() for hand in Hand}
        self._samples: dict[Hand, list[SensorSample]] = defaultdict(list)

    def begin(self) -> None:
        self._samples.clear()

    def collect(self, sample: SensorSample) -> None:
        self._samples[sample.hand].append(sample)

    def finish(self) -> dict[Hand, Calibration]:
        for hand, samples in self._samples.items():
            if not samples:
                continue
            count = len(samples)
            mean = lambda getter: sum(getter(s) for s in samples) / count
            self.values[hand] = Calibration(
                gyro_bias=Vector3(mean(lambda s: s.gyro_dps.x), mean(lambda s: s.gyro_dps.y), mean(lambda s: s.gyro_dps.z)),
                neutral_orientation=Vector3(mean(lambda s: s.orientation_deg.x), mean(lambda s: s.orientation_deg.y), mean(lambda s: s.orientation_deg.z)),
            )
        return self.values

    def apply(self, sample: SensorSample) -> SensorSample:
        value = self.values[sample.hand]
        return SensorSample(
            hand=sample.hand, timestamp_ns=sample.timestamp_ns, sequence=sample.sequence,
            buttons=sample.buttons, stick_x=sample.stick_x, stick_y=sample.stick_y,
            stick2_x=sample.stick2_x, stick2_y=sample.stick2_y,
            trigger_left=sample.trigger_left, trigger_right=sample.trigger_right,
            gyro_dps=sample.gyro_dps.minus(value.gyro_bias), acceleration_g=sample.acceleration_g,
            orientation_deg=sample.orientation_deg.minus(value.neutral_orientation),
            battery_percent=sample.battery_percent, connected=sample.connected,
        )


class SensorFilterPipeline:
    def __init__(self, alpha: float = 0.42) -> None:
        self.alpha = alpha
        self._previous: dict[Hand, SensorSample] = {}

    def apply(self, sample: SensorSample) -> SensorSample:
        previous = self._previous.get(sample.hand)
        if previous is None:
            self._previous[sample.hand] = sample
            return sample
        blend = lambda current, old: current.scaled(self.alpha).minus(old.scaled(self.alpha - 1.0))
        filtered = SensorSample(
            hand=sample.hand, timestamp_ns=sample.timestamp_ns, sequence=sample.sequence,
            buttons=sample.buttons, stick_x=sample.stick_x, stick_y=sample.stick_y,
            stick2_x=sample.stick2_x, stick2_y=sample.stick2_y,
            trigger_left=sample.trigger_left, trigger_right=sample.trigger_right,
            gyro_dps=blend(sample.gyro_dps, previous.gyro_dps),
            acceleration_g=blend(sample.acceleration_g, previous.acceleration_g),
            orientation_deg=blend(sample.orientation_deg, previous.orientation_deg),
            battery_percent=sample.battery_percent, connected=sample.connected,
        )
        self._previous[sample.hand] = filtered
        return filtered
