from __future__ import annotations

import socket
import struct
from time import monotonic

from .model import SensorSample


# Matches renderer/core/nhl_head_look_input.h's NhlRelativeHeadLookPacket
# exactly (little-endian, tightly packed, both ends run on the same Windows
# machine so no network byte-order conversion is needed): magic, version,
# flags, yaw_axis, pitch_axis, sequence.
_MAGIC = 0x4B4C484E  # 'NHLK'
_VERSION = 1
_PACKET_FORMAT = "<IHHffI"


class HeadLookPublisher:
    """Publishes a spare physical stick as an independent head-look signal.

    Deliberately bypasses VirtualState/right_stick entirely: this is NOT the
    same path Skill Stick gestures use, so it can never be overwritten by
    macro/gesture output and never colors what the game's virtual Xbox
    controller sees. NHL's generic HeadLookInput abstraction treats JoyMoCo as
    just the first of several possible providers; this class only implements
    the relative-axis (spring-return stick) side of that contract.
    """

    def __init__(self, *, enabled: bool, controller: str, axis_x: str, axis_y: str,
                 invert_x: bool, invert_y: bool, rotation: str, host: str, port: int) -> None:
        self.enabled = enabled
        self.controller = controller
        self.axis_x, self.axis_y = axis_x, axis_y
        self.invert_x, self.invert_y = invert_x, invert_y
        self.rotation = rotation
        self.address = (host, port)
        self._sequence = 0
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM) if enabled else None
        # For the Mapper tab's live readout -- last axes actually sent, and
        # when, so the GUI can show "sending" vs "no signal" without needing
        # a socket of its own to listen back.
        self.last_yaw = 0.0
        self.last_pitch = 0.0
        self.last_sent_monotonic = 0.0

    @classmethod
    def from_profile(cls, config: dict) -> "HeadLookPublisher":
        return cls(
            enabled=bool(config.get("enabled", False)),
            controller=str(config.get("controller", "right")),
            axis_x=str(config.get("axis_x", "stick_x")),
            axis_y=str(config.get("axis_y", "stick_y")),
            invert_x=bool(config.get("invert_x", False)),
            invert_y=bool(config.get("invert_y", False)),
            rotation=str(config.get("rotation", "normal")),
            host=str(config.get("host", "127.0.0.1")),
            port=int(config.get("port", 38471)),
        )

    def publish(self, sample: SensorSample) -> None:
        if not self.enabled or sample.hand.value != self.controller:
            return
        if not sample.connected:
            self._send(0.0, 0.0)
            return
        x = getattr(sample, self.axis_x, 0.0)
        y = getattr(sample, self.axis_y, 0.0)
        x, y = self._rotate(x, y)
        self._send(-x if self.invert_x else x, -y if self.invert_y else y)

    def _rotate(self, x: float, y: float) -> tuple[float, float]:
        # Same clockwise/counterclockwise/180 axis-swap convention as the left/right
        # stick passthrough rotation in engine.py's _stick_value, so "rotate right
        # 90°" means the same physical thing everywhere in the mapper.
        if self.rotation == "clockwise": return y, -x
        if self.rotation == "counterclockwise": return -y, x
        if self.rotation == "180": return -x, -y
        return x, y

    def _send(self, yaw_axis: float, pitch_axis: float) -> None:
        yaw_axis, pitch_axis = max(-1.0, min(1.0, yaw_axis)), max(-1.0, min(1.0, pitch_axis))
        self.last_yaw, self.last_pitch, self.last_sent_monotonic = yaw_axis, pitch_axis, monotonic()
        if not self._socket:
            return
        packet = struct.pack(_PACKET_FORMAT, _MAGIC, _VERSION, 0, yaw_axis, pitch_axis, self._sequence)
        self._sequence = (self._sequence + 1) & 0xFFFFFFFF
        try:
            self._socket.sendto(packet, self.address)
        except OSError:
            # A missing/unreachable NHL process must never disrupt JoyMoCo's
            # own input processing -- best-effort, drop and continue.
            pass

    def is_active(self, timeout: float = 0.5) -> bool:
        """True if actually sending right now -- for the Mapper tab's status light."""
        return self.enabled and (monotonic() - self.last_sent_monotonic) < timeout

    def set_enabled(self, enabled: bool) -> None:
        # The socket is created lazily on first enable (and closed on
        # disable) rather than at construction time, since a profile-loaded
        # publisher may start disabled and get turned on later from the GUI.
        self.enabled = enabled
        if enabled and not self._socket:
            self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        elif not enabled and self._socket:
            self._socket.close()
            self._socket = None

    def set_port(self, port: int) -> None:
        self.address = (self.address[0], int(port))

    def close(self) -> None:
        if self._socket:
            self._socket.close()
            self._socket = None
