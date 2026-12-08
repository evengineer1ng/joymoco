from __future__ import annotations

from dataclasses import dataclass

from .model import Hand, SensorSample


XBOX_BUTTONS = ("a", "b", "x", "y", "lb", "rb", "back", "start", "home", "ls", "rs",
                "dpad_up", "dpad_down", "dpad_left", "dpad_right")

# A plain Xbox-class gamepad exposed as a rig device (key "gamepad:<serial or name>") always reads with
# this fixed layout, regardless of which SDL driver backs it: axes 0-5 are LX, LY, RX, RY, LT, RT (Y already
# flipped so up is positive, like the Joy-Con path), buttons 0-10 are the names below, hat 0 is the D-pad.
# "gamepad:*" in a profile matches whichever such pad is connected, so one generic profile fits any pad.
GAMEPAD_RIG_AXES = ("left_x", "left_y", "right_x", "right_y", "left_trigger", "right_trigger")
GAMEPAD_RIG_BUTTONS = ("a", "b", "x", "y", "lb", "rb", "back", "start", "home", "ls", "rs")
GAMEPAD_RIG_WILDCARD = "gamepad:*"


@dataclass(frozen=True, slots=True)
class RawRigDevice:
    key: str
    name: str
    axes: tuple[int, ...]
    buttons: tuple[bool, ...]
    hats: tuple[int, ...] = ()


def _signed(raw: int, spec: dict) -> float:
    low = float(spec.get("min", -32768)); center = float(spec.get("center", 0)); high = float(spec.get("max", 32767))
    value = (raw - center) / max(1.0, high - center) if raw >= center else (raw - center) / max(1.0, center - low)
    if spec.get("max_angle_degrees") is not None:
        angle = float(spec["max_angle_degrees"])
        travel = float(spec.get("wheel_range_degrees", 900))
        if angle <= 0 or travel <= 0:
            raise ValueError("Steering angle and hardware travel must be positive")
        value *= travel / (2 * angle)
    value = max(-1.0, min(1.0, value))
    if spec.get("invert"): value = -value
    deadzone = max(0.0, min(.95, float(spec.get("deadzone", .02))))
    if abs(value) <= deadzone: return 0.0
    normalized = (abs(value) - deadzone) / (1.0 - deadzone)
    curve = max(.1, min(5.0, float(spec.get("curve", 1.0))))
    return normalized ** curve * (1 if value > 0 else -1)


def _pedal(raw: int, spec: dict) -> float:
    released = float(spec.get("released", -32768)); pressed = float(spec.get("pressed", 32767))
    value = (raw - released) / (pressed - released) if pressed != released else 0.0
    if spec.get("invert"): value = 1.0 - value
    deadzone = max(0.0, min(.95, float(spec.get("deadzone", .02))))
    value = max(0.0, min(1.0, value))
    return 0.0 if value <= deadzone else (value - deadzone) / (1.0 - deadzone)


def _pedal_range(rest: int | None) -> tuple[int, int] | None:
    # Pedals differ: many rest at +32767 and go down, others (Thrustmaster Sim Pedals) rest at -32768 and go
    # up. Treat the observed resting value as released and the far end as pressed. None = not observed yet.
    if rest is None: return None
    return (-32768, 32767) if rest < 0 else (32767, -32768)


def auto_rig_config(devices: list[RawRigDevice], rest: dict | None = None) -> dict:
    """Create conservative defaults; explicit profile settings always win.

    rest: {(device key, axis): resting value} seen shortly after the device appeared. When given, pedal axes
    without a learned resting value are left unmapped rather than guessed (a wrong guess holds the trigger
    fully down). Without it, pedals are assumed to rest at +32767.
    """
    axes, buttons = {}, []
    # Prefer an explicitly named wheel over a generic base/racing adapter when several are present.
    wheel = (next((d for d in devices if "wheel" in d.name.lower()), None)
             or next((d for d in devices if "base" in d.name.lower()), None)
             or next((d for d in devices if "racing" in d.name.lower()), None))
    pedals = next((d for d in devices if "pedal" in d.name.lower()), None)
    if wheel and wheel.axes:
        axes["left_x"] = {"device": wheel.key, "axis": 0, "deadzone": .015}
        buttons.extend({"device": wheel.key, "button": i, "target": target}
                       for i, target in enumerate(XBOX_BUTTONS[:len(wheel.buttons)]))
    if pedals:
        for target, axis in (("right_trigger", 0), ("left_trigger", 1)):
            if len(pedals.axes) <= axis: continue
            span = (32767, -32768) if rest is None else _pedal_range(rest.get((pedals.key, axis)))
            if span: axes[target] = {"device": pedals.key, "axis": axis, "released": span[0], "pressed": span[1]}
    return {"enabled": bool(axes or buttons), "axes": axes, "buttons": buttons}


def axis_specs(spec) -> list[dict]:
    """An axis target holds one source dict, or a list of them when several devices drive the same output."""
    if spec is None: return []
    return [item for item in spec if isinstance(item, dict)] if isinstance(spec, list) else [spec]


def _resolve(by_key: dict[str, RawRigDevice], key: str) -> RawRigDevice | None:
    if key == GAMEPAD_RIG_WILDCARD:
        return next((device for device in by_key.values() if device.key.startswith("gamepad:")), None)
    return by_key.get(key)


def _stronger(current: float, candidate: float) -> float:
    # Several sources on one output (wheel + stick on left_x, pedal + trigger on right_trigger): neutral
    # from either must not erase movement from the other, so the larger deflection wins.
    return candidate if abs(candidate) > abs(current) else current


def combine_rig(devices: list[RawRigDevice], config: dict, sequence: int = 0) -> SensorSample:
    by_key = {device.key: device for device in devices}
    values = {"left_x": 0.0, "left_y": 0.0, "right_x": 0.0, "right_y": 0.0,
              "left_trigger": 0.0, "right_trigger": 0.0}
    for target, specs in config.get("axes", {}).items():
        for spec in axis_specs(specs):
            device = _resolve(by_key, str(spec.get("device", ""))); index = int(spec.get("axis", -1))
            if not device or not 0 <= index < len(device.axes) or target not in values: continue
            if spec.get("pedal_to_stick") and not target.endswith("trigger"):
                value = _pedal(device.axes[index], dict(spec, invert=False))
                value = -value if spec.get("invert") else value
            else:
                value = _pedal(device.axes[index], spec) if target.endswith("trigger") else _signed(device.axes[index], spec)
            values[target] = _stronger(values[target], value)
    pressed = set()
    for spec in config.get("hats", []):
        device = _resolve(by_key, str(spec.get("device", ""))); index = int(spec.get("hat", 0))
        if device and 0 <= index < len(device.hats):
            for mask, target in ((1, "dpad_up"), (2, "dpad_right"), (4, "dpad_down"), (8, "dpad_left")):
                if device.hats[index] & mask: pressed.add(target)
    for spec in config.get("buttons", []):
        device = _resolve(by_key, str(spec.get("device", ""))); index = int(spec.get("button", -1)); target = str(spec.get("target", ""))
        if device and 0 <= index < len(device.buttons) and device.buttons[index]:
            if target in XBOX_BUTTONS: pressed.add(target)
            elif target in {"left_trigger", "right_trigger"}: values[target] = 1.0
    return SensorSample(hand=Hand.CONTROLLER, sequence=sequence, buttons=frozenset(pressed),
        stick_x=values["left_x"], stick_y=values["left_y"], stick2_x=values["right_x"], stick2_y=values["right_y"],
        trigger_left=values["left_trigger"], trigger_right=values["right_trigger"],
        connected=not config.get("require_devices") or any(_resolve(by_key, key) for key in config["require_devices"]))
