# JoyMoCo

JoyMoCo is a Windows-first, local dual Joy-Con motion-to-XInput mapper. It is a new application inspired by MoCo's configurable output ideas; it contains no camera, MediaPipe, pose-estimation, cloud, or ML pipeline.

This repository is a real-hardware-only checkpoint: the UI, SDL3 Joy-Con adapter, profile loader, calibration/filter pipeline, deterministic gestures, mapping engine, macro scheduler, diagnostics, emergency reset, Joy-Con rumble output, and optional Xbox 360 output are implemented. Hardware verification remains explicitly incomplete; see [STATUS.md](docs/STATUS.md).

## Run the checkpoint

Use Python 3.11 or 3.12 on Windows:

```powershell
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -e .
joymoco
```

To create a virtual Xbox 360 controller, install the final official ViGEmBus release, then:

```powershell
python -m pip install -e ".[windows]"
joymoco --virtual
```

Run tests with `python -m pytest`. The official SDL 3.4.10 x64 runtime is included at the project root and loaded by absolute path. Pair both real Joy-Cons in Windows, then run `joymoco`. There is no simulated-controller runtime mode.

## Safety

The engine neutralizes every button, stick, and trigger when the app closes, a macro is cancelled, or processing throws. The Devices page also has an emergency-reset button.

## Creating profiles

Use **File → New profile** to create an empty game-agnostic profile. The single Mapper surface provides ordinary forms for controller inputs, sensor conditions, thresholds, timing, Xbox buttons, and saved actions. It also supports adding, duplicating, editing, and deleting entries. Edits take effect immediately and are written only when you choose Save or Save as. JSON is an internal export format, not a required user workflow.

The normal workflow does not require JSON: choose an Xbox output row, enable Motion when needed, press **Record macro**, and perform the controller macro during the fixed four-second capture after the three-second countdown. Calibration likewise gives three seconds to reach the neutral position before collecting two seconds of still data.

See [architecture](docs/ARCHITECTURE.md), [profile specification](docs/PROFILE_FORMAT.md), [user guide](docs/USER_GUIDE.md), [troubleshooting](docs/TROUBLESHOOTING.md), and [dependencies/licenses](docs/DEPENDENCIES.md).
