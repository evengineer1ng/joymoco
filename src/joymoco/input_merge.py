"""Combine independent physical rig and Joy-Con output without changing either source."""
from .model import VirtualState


def merge_rig_state(joy, rig):
    if rig is None or not rig.connected:
        return VirtualState(set(joy.buttons), joy.left_stick, joy.right_stick, joy.left_trigger, joy.right_trigger)
    def axis(a, b):
        # Neutral from either source must not erase movement from the other.
        # Opposing inputs use the larger deflection; equal values favor Joy-Cons.
        return b if abs(b) > abs(a) else a
    return VirtualState(
        set(joy.buttons) | set(rig.buttons),
        (axis(joy.left_stick[0], rig.stick_x), axis(joy.left_stick[1], rig.stick_y)),
        (axis(joy.right_stick[0], rig.stick2_x), axis(joy.right_stick[1], rig.stick2_y)),
        max(joy.left_trigger, rig.trigger_left), max(joy.right_trigger, rig.trigger_right))
