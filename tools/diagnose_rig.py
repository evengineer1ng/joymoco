from __future__ import annotations

import argparse
from time import sleep

from joymoco.devices import SdlJoyConService


def main() -> None:
    parser = argparse.ArgumentParser(description="Sample raw racing-rig controls without creating virtual output")
    parser.add_argument("--seconds", type=float, default=3.0)
    args = parser.parse_args()
    service = SdlJoyConService()
    service.start(lambda _: None)
    try:
        sleep(1.2)
        samples: dict[str, list[tuple[tuple[int, ...], tuple[bool, ...]]]] = {}
        end_steps = max(1, round(max(.25, args.seconds) * 100))
        for _ in range(end_steps):
            for key, handle in list(service._rig_handles.items()):
                info = service.rig_catalog[key]
                axes = tuple(int(service._sdl.SDL_GetJoystickAxis(handle, i)) for i in range(info["axes"]))
                buttons = tuple(bool(service._sdl.SDL_GetJoystickButton(handle, i)) for i in range(info["buttons"]))
                samples.setdefault(key, []).append((axes, buttons))
            sleep(.01)
        for key, readings in samples.items():
            info = service.rig_catalog[key]
            print(f"DEVICE {key} | {info['name']}")
            for axis in range(info["axes"]):
                values = [reading[0][axis] for reading in readings]
                print(f"  axis {axis}: min={min(values):6d} max={max(values):6d} last={values[-1]:6d}")
            always = [button for button in range(info["buttons"]) if all(reading[1][button] for reading in readings)]
            sometimes = [button for button in range(info["buttons"])
                         if any(reading[1][button] for reading in readings) and button not in always]
            print(f"  buttons held for entire sample: {always or 'none'}")
            print(f"  buttons intermittently active: {sometimes or 'none'}")
    finally:
        service.stop()


if __name__ == "__main__":
    main()
