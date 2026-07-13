# Profile format v1

A profile is UTF-8 JSON. Required top-level fields are `profile_version`, `name`, `game`, `calibration`, `mappings`, `gestures`, `macros`, and `rumble`. Unknown fields are preserved by the editor design for forward compatibility.

Mappings contain a stable `id`, `source`, `output`, optional `layer`, and `enabled`. Sources currently implemented are `stick`, `button`, and proportional `gyro_analog`. Gestures are generic `threshold` or `staged` definitions. Every stage contains any number of controller, sensor-field, axis, minimum, maximum, and held-button conditions plus an optional timeout. Nothing in the format names or privileges a particular game. Macros contain ordered steps with per-step `delay_ms`; supported steps are button press/release, sticks, triggers, and reset.

Values for sticks use `[-1, 1]`; triggers use `[0, 1]`; gyro uses degrees/second; acceleration uses g; orientation uses degrees; durations use milliseconds.
