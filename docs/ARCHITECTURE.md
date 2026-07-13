# Architecture

The high-rate device callback never depends on the UI. `JoyConDeviceService` emits timestamped `SensorSample` values. Calibration and filtering produce normalized samples; deterministic gesture state machines and direct mapping rules update one central `VirtualState`; `MacroRunner` schedules absolute monotonic deadlines; `VirtualGamepadService` publishes the complete state. Diagnostics observe each boundary.

Dependency direction is inward: UI → orchestration → domain services → immutable samples. SDL3 and vgamepad are adapters, not domain dependencies. A future virtual-controller implementation can replace ViGEm without changing profiles or gestures.

An emergency reset owns the invariant that no output survives disconnect, profile change, cancellation, exception, or shutdown. SDL rumble output is implemented; game-generated rumble capture and mapper feedback will remain separate commands routed through a non-blocking haptic queue.

SDL is initialized with Joy-Con combination disabled so left and right devices retain independent sticks, IMUs, serial identities, and rumble channels. This hint must be applied before SDL initializes its gamepad subsystem.

## Prior MoCo investigation

Reviewed `F:\mocomac` and `F:\moco-mac`. Reusable concepts were atomic JSON saves, normalized analog axes, output neutralization, bounded runtime telemetry, cooldowns, and explicit recognition diagnostics. Camera features, pose gates, MediaPipe tracking, learned classifiers, body-coordinate profiles, and camera UI were rejected. No source was copied; the new data model is Joy-Con-native.
