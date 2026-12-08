# Profile format v1

A profile is UTF-8 JSON. Required top-level fields are `profile_version`, `name`, `game`, `calibration`, `mappings`, `gestures`, `macros`, and `rumble`. Unknown fields are preserved by the editor design for forward compatibility.

`pointer_mode` is an optional profile-level overlay. Its arbitrary `hold` binding captures the selected controller's current orientation as a temporary center. Orientation displacement then generates relative Windows mouse movement without warping the cursor. Releasing Hold immediately discards that center, releases mouse buttons, and leaves the cursor where it is. Hold and click bindings are consumed only while active; unrelated inputs continue normally.

```json
"pointer_mode": {
  "enabled": true,
  "bindings": {
    "hold": {"controller": "right", "button": "home"},
    "left": {"controller": "right", "button": "zr"},
    "right": {"controller": "right", "button": "r"}
  },
  "axes": ["z", "y"],
  "sensitivity_x": 20.0, "sensitivity_y": 20.0,
  "invert_x": false, "invert_y": false,
  "deadzone_deg": 0.75, "smoothing": 0.25,
  "max_velocity": 2200.0, "response_curve": 1.0
}
```

Sensitivity is pixels per degree at curve `1.0`; the response-curve exponent optionally accelerates larger rotations. Smoothing ranges from `0` (none) through `0.95` (heavy), deadzone is degrees, maximum velocity is pixels/second, and `axes` chooses the horizontal and vertical orientation axes. The Mapper's **Pointer Mode…** dialog edits these settings.

`gyro_steering` is an optional profile-level driving mode for a single motion-capable `primary` pad. The pad always passes through by physical Xbox position; holding `toggle_button` for `hold_ms` toggles steering, consumes that button, and captures the current orientation as center. While active, tilt replaces only Xbox left-stick X and preserves the physical left-stick Y value. Runtime steering always starts off and resets off on disconnect, profile changes, emergency reset, and shutdown.

```json
"gyro_steering": {
  "enabled": true, "controller": "primary", "toggle_button": "capture", "hold_ms": 500,
  "axis": "z", "invert": false, "full_lock_deg": 45.0, "deadzone_deg": 3.0,
  "response_curve": 1.35, "smoothing": 0.25
}
```

`full_lock_deg` is the tilt from the activation center that produces full stick travel. `deadzone_deg` is removed and the remaining range rescaled before `response_curve` is applied. Smoothing ranges from `0` (none) to `0.95` (heavy). Use **Gyro Steering…** on the Mapper page to edit these settings.

Mappings contain a stable `id`, `source`, `output`, optional `layer`, and `enabled`. Sources currently implemented are `stick`, `button`, and proportional `gyro_analog`. Gestures are generic `threshold` or `staged` definitions. Every stage contains any number of controller, sensor-field, axis, minimum, maximum, and held-button conditions plus an optional timeout. Nothing in the format names or privileges a particular game. Macros contain ordered steps with per-step `delay_ms`; supported steps are button press/release, sticks, triggers, and reset.

`controller` values are `left`, `right`, `primary`, `left_leg`, `right_leg`, and `controller`. `left`/`right` are the hand-held Joy-Cons (buttons and motion); `left_leg`/`right_leg` are a second pair worn elsewhere (pockets, straps) for motion-only conditions — Devices auto-assigns the first left/right Joy-Con it sees to `left`/`right` and a second Joy-Con of the same handedness to the matching leg slot, always overridable per-profile in the `assignments` map. `primary` is a single combined motion stream (e.g. one DS4/DS5/Switch Pro pad). The gesture editor's "both" controller choice expands to `left` + `right` only.

`controller` is a plain gamepad with no motion sensor (e.g. an Xbox controller) held for buttons/sticks/triggers instead of a Joy-Con pair. Its buttons, both sticks, and both triggers pass straight through to the virtual output automatically — no mapping entries are needed for it — while its buttons remain available like any other controller's for gesture conditions, so a staged gesture can combo a held gamepad button with leg motion (e.g. hold `rb` on `controller` while kicking `right_leg`). Devices auto-assigns the first plain gamepad it sees to this slot.

Values for sticks use `[-1, 1]`; triggers use `[0, 1]`; gyro uses degrees/second; acceleration uses g; orientation uses degrees; durations use milliseconds. Condition/mapping `field` may be `gyro_dps`, `acceleration_g`, `orientation_deg`, `stick_x`, `stick_y`, `stick2_x`, `stick2_y`, `trigger_left`, or `trigger_right` (the `stick2_*`/`trigger_*` fields only carry data from a `controller`-slot gamepad; Joy-Cons leave them at 0).

An optional `rig` block combines any number of raw SDL joystick devices into the `controller` slot. Device keys are
stable when the device exposes a serial number. Axis targets are `left_x`, `left_y`, `right_x`, `right_y`,
`left_trigger`, and `right_trigger`. Stick axes accept `min`, `center`, `max`, `invert`, `deadzone`, and `curve`;
`curve` is an exponent where `1.0` is linear, values above 1 soften response near center, and values below 1 make
the center more aggressive. Triggers
accept `released`, `pressed`, `invert`, and `deadzone`. Buttons name a raw button index and Xbox target:

```json
"rig": {
  "enabled": true,
  "axes": {
    "left_x": {"device": "joystick:My Wheel", "axis": 0, "min": -32768, "center": 0, "max": 32767},
    "right_trigger": {"device": "joystick:My Pedals", "axis": 0, "released": 32767, "pressed": -32768},
    "left_trigger": {"device": "joystick:My Pedals", "axis": 1, "released": 32767, "pressed": -32768}
  },
  "buttons": [{"device": "joystick:My Wheel", "button": 0, "target": "a"}]
}
```

A handheld Xbox pad kept beside the rig (for on-foot sections of a driving game, say) joins the rig too, rather than
competing with it for the `controller` slot: whenever `rig.enabled` is true, any Xbox-class gamepad no hand slot
claimed is opened as rig device `gamepad:<serial>`, and the wildcard key `gamepad:*` matches whichever such pad is
connected so one generic profile fits any pad. It always reads with a fixed layout regardless of driver: axes `0`–`5`
are `left_x`, `left_y`, `right_x`, `right_y`, `left_trigger`, `right_trigger` (Y already flipped so up is positive;
triggers rest at `0`), buttons `0`–`10` are `a`, `b`, `x`, `y`, `lb`, `rb`, `back`, `start`, `home`, `ls`, `rs`, and hat
`0` is the D-pad. Because the wheel and the pad's left stick both want `left_x` (likewise pedals and the pad's
triggers), an axis target may hold a **list** of sources instead of one dict; the larger deflection wins each tick, so
a resting stick never erases a turned wheel and vice versa. `profiles/generic xbox rig.json` is the reference: every
pad button, D-pad direction, stick and trigger is listed explicitly under `gamepad:*` next to the rig's own bindings:

```json
"axes": {
  "left_x": [
    {"device": "joystick:My Wheel", "axis": 0, "deadzone": 0.015, "curve": 1.3, "max_angle_degrees": 45},
    {"device": "gamepad:*", "axis": 0, "deadzone": 0.08}
  ],
  "left_y": {"device": "gamepad:*", "axis": 1, "deadzone": 0.08},
  "right_trigger": [
    {"device": "joystick:My Pedals", "axis": 0, "released": 32767, "pressed": -32768},
    {"device": "gamepad:*", "axis": 5, "released": 0, "pressed": 32767}
  ]
},
"buttons": [{"device": "gamepad:*", "button": 0, "target": "a"}, {"device": "gamepad:*", "button": 4, "target": "lb"}],
"hats": [{"device": "gamepad:*", "hat": 0}]
```

Pin `assignments.controller` to `"none"` in such a profile so the pad can never grab the slot on its own while the
wheel is unplugged and double up. Game rumble aimed at the `controller` slot reaches the first rig pad.

Button names on a Joy-Con-labeled hand (`left`/`right`/`primary`/`left_leg`/`right_leg`) include `ls`/`rs` for the stick click and `sl`/`sr` for the rail buttons, matched regardless of whether the device is a direct Joy-Con connection or bridged through a DS4/PS4-emulating tool (e.g. Switch2Connect): a Joy-Con's ZL/ZR have no analog travel, so a bridge reporting them as a fully-on/off trigger axis still synthesizes `zl`/`zr` button presses from that axis crossing `0.5`; likewise SL/SR have no DS4 equivalent, so a bridge reporting them as a touchpad tap synthesizes `sl`/`sr` from which half of the touchpad the tap landed on. Profiles don't need to know or care which physical path a button came in on.

A `gyro_analog` mapping targeting `left_trigger`/`right_trigger` ramps that trigger continuously between an optional `base` (floor, default `0`) and `max` (ceiling, default `1`) proportional to the magnitude of its motion `field`/`axis`. Two ways to calibrate that magnitude: a flat `scale` factor applied to the raw reading (`abs(scale * raw)`, clamped `[0, 1]`), or — preferred, since it's what the Mapper's "Hustle?" recording produces — an explicit `floor`/`peak` pair in the sensor's own units (e.g. °/s), linearly interpolated: at or below `floor` the mapping sits at `base`, at or above `peak` it's fully at `max`. An optional `gate` (`{"controller", "field", "min"/"max"}`, same semantics as a condition) makes the mapping a no-op — leaving whatever `controller`-slot passthrough or prior value was already there — unless the gate's own condition holds, so the ramp only applies while e.g. a real controller's trigger is held past a threshold:

```json
{
  "id": "right_trigger-hustle-ramp", "enabled": true, "layer": "default",
  "source": {"type": "gyro_analog", "controller": "right_leg", "field": "gyro_dps", "axis": "x",
    "floor": 80.0, "peak": 320.0, "base": 0.5, "max": 1.0,
    "gate": {"controller": "controller", "field": "trigger_right", "min": 0.2}},
  "output": {"control": "right_trigger"}
}
```

The Mapper surface's per-row "Hustle?" checkbox (trigger rows only) authors exactly this without hand-writing JSON: checking it and clicking **Record variant** runs a two-stage capture — hold your gate control (e.g. RT) through a normal-pace "min hustle" motion, then a second countdown for an all-out "max hustle" — and derives `controller`/`axis`/`floor`/`peak` from whichever connected leg (preferred) or hand shows the clearest gyro swing, and `gate` from whichever controller had a trigger held above half-travel throughout both recordings. The result is written straight to `mappings` (id `<target>-hustle-ramp`, re-recording replaces it), not to `gestures`/`macros` — it's a continuous mapping, not a discrete event, so it's independent of and cannot conflict with a gesture's `hold_until_release`, which only ever applies to macro-triggered gesture variants.

A `gate` may also key off a held button instead of an analog threshold: `{"controller", "button"}` (no `field`/`min`/`max`) makes the mapping a no-op unless that exact button name is currently held on that hand's sample — e.g. `{"controller": "right", "button": "sl"}` keeps a mapping inert until SL is held on the right hand.

A `pose_stick` mapping is a "dangle stick": hold a gate button and whichever of a small set of recorded poses (e.g. `left`, `right`, `up_left`, `down`) your current tilt is *closest to* becomes the stick's output — a nearest-neighbor classifier, not a proportional ramp, because games that read the stick as a discrete direction (a hockey skill stick, a fighting-game input) only care which edge you're pinned at, not the exact analog value along the way. Its `field`/`axes` pick which 2 raw orientation axes carry the signal; `poses` maps pose names to `[delta_h, delta_v]` — each pose's offset from *center*, in the sensor's own units (e.g. °), where center is **not** a fixed calibration-time value but wherever the hand happened to be pointed the instant the gate button was last pressed. That's what makes it self-recentering: grip the controller differently each time you hold the button and it still reads as neutral. Pose names must be one of `left`, `right`, `up_left`, `up_right`, `down`, `down_left`, `down_right`, each with a fixed unit-ish output vector baked into the engine (e.g. `right` → `(1, 0)`, `down_left` → a full 45° diagonal `(-0.707, -0.707)`). `up_left`/`up_right` are the exception: they lean mostly horizontal, only 20° above the x-axis (`(∓0.940, 0.342)`), rather than a full diagonal — a full 45° diagonal's vertical component turned out to be enough to cross some games' own "flick the stick up = shoot" threshold, which matters here since plain `up` is deliberately never a pose (that's usually already bound to shooting elsewhere in a hockey profile). An implicit `neutral` pose always competes at `(0, 0)` too, so a tilt closer to center than to any recorded pose outputs `(0, 0)` rather than snapping somewhere — plain nearest-neighbor puts that boundary exactly halfway to every pose, which tends to read as "way too eager" to leave center for the slightest tilt. An optional `neutral_bias` (default `1.0`) shrinks neutral's *effective* distance by that factor, so a pose has to be genuinely closer, not just closer than dead-center, before it wins — `1.8`–`2.5` is a reasonable range to try. Note this can't fully compensate for wildly inconsistent pose recordings (e.g. one pose calibrated with a 10x smaller lean than the others will still be disproportionately easy to trigger relative to how far you can comfortably tilt) — `neutral_bias` tunes overall commitment, it isn't a substitute for recording each pose with roughly matched, deliberate effort. An optional `rotation` (`normal`/`clockwise`/`counterclockwise`/`180`, same convention as a `stick` mapping) rotates the final classified vector, letting you remap which physical tilt reaches which output direction without re-recording. Critically, the moment the gate closes the mapping disengages exactly once — output snaps to `(0, 0)` and the remembered center is discarded — then goes completely silent so anything else driving the stick (physical stick passthrough, a discrete gesture) isn't perpetually overridden just because the gate happens to be closed; it never holds the last pose after release.

An optional `anchor` (`{"controller", "field"}`, `field` defaults to the mapping's own `field`) names a second hand whose reading on the same `axes` is subtracted from the primary `controller`'s before anything else sees the value — both when the center is captured at gate-press and on every live sample after. This is for a two-handed grip (e.g. a hockey stick) where one hand does the actual dangle motion but both hands pick up rotation the body/torso contributes just by turning while skating: with an anchor, that shared rotation cancels out of the delta entirely, no matter how large it is, and only the hands' motion *relative to each other* drives the pose. It does not cancel independent per-sensor gyro drift — each Joy-Con's own drift is uncorrelated with the other's — only rotation the two hands genuinely share:

```json
{
  "id": "right-stick-follow", "enabled": true, "layer": "default",
  "source": {"type": "pose_stick", "controller": "left", "field": "orientation_deg", "axes": ["z", "y"],
    "rotation": "normal", "neutral_bias": 1.8, "anchor": {"controller": "right"}, "gate": {"controller": "right", "button": "sl"},
    "poses": {"left": [-40.2, 1.3], "right": [38.7, -0.5], "down": [0.8, -35.6],
      "up_left": [-30.1, 25.4], "up_right": [29.8, 24.1], "down_left": [-28.4, -30.2], "down_right": [27.9, -29.8]}},
  "output": {"control": "right_stick"}
}
```

The Mapper surface's header-level "Right stick follows motion while a button is held" checkbox plus **Record right-stick follow…** button authors this without hand-writing JSON: an 8-stage capture — hold the intended gate button and hold each pose in turn (starting with a neutral/resting pose, then left, right, up-left, up-right, down, down-left, down-right; plain "up" is skipped since that's typically already used for shooting) — derives the gate from whichever button was held throughout every stage, and derives `axes` from whichever 2 raw orientation axes (of x/y/z) actually spread the 7 directional poses apart from the neutral one, using each pose's median reading during its stage (a static hold, not a sweep) relative to the neutral stage's median as its `poses` delta. The result is a single mapping (id `right-stick-follow`, re-recording replaces it); the checkbox just flips its `enabled` flag without re-recording, and the "Orientation" dropdown and "Deadzone" spinbox next to it update `rotation`/`neutral_bias` live in place, no re-recording needed to retune feel.

For a one-shot action whose *intensity* should track windup rather than being continuously held (e.g. a soccer shot: press Shoot, kick, and a harder kick should charge a more powerful shot), a staged gesture's motion condition may carry `power_floor`/`power_peak` (same units as the condition's `field`) alongside its normal `min`/`max` firing threshold — `min`/`max` decide *whether* the stage fires at all, `power_floor`/`power_peak` separately calibrate how hard *this particular* firing was, normalized to `0..1`. That normalized value is exposed as `magnitude` on the fired `GestureEvent` and passed into `MacroRunner.start()` as `power`. A macro step can then use `power_delay_ms` (`{"min", "max"}`, milliseconds) instead of a fixed `delay_ms` — its actual delay linearly interpolates between those bounds off the firing magnitude, e.g. a `button_release` step held only briefly for a soft trigger and much longer for a hard one, mimicking a charge-and-release power meter:

```json
{
  "id": "b-power-shot", "type": "staged", "enabled": true, "cooldown_ms": 250, "macro": "xbox-b-power-output",
  "xbox_target": "b", "variant_name": "Power shot", "capture_motion": true, "stages": [
    {"name": "press", "conditions": [{"controller": "right", "button_pressed": "b"}]},
    {"name": "kick", "timeout_ms": 1200, "conditions": [
      {"controller": "right_leg", "field": "gyro_dps", "axis": "x", "min": 48,
        "power_floor": 80.0, "power_peak": 320.0}]}
  ]
}
```
```json
{"id": "xbox-b-power-output", "steps": [
  {"type": "button_press", "button": "b"},
  {"type": "button_release", "button": "b", "power_delay_ms": {"min": 90, "max": 450}}
]}
```

The Mapper surface's per-row "Power?" checkbox (simple button rows only) authors this the same way Hustle does: check it, **Record variant**, then a soft-kick recording followed by a hard-kick recording. It reuses the same press-detection as a normal button recording for the gate stage, then derives the kick's controller/axis/floor/peak from whichever connected leg (preferred) or hand shows the clearest swing in the hard-kick recording, sets the firing threshold safely below the soft kick's amplitude so weak kicks still register as a (weak) shot, and fixes the hold-duration bounds at 90–450ms. Written to `gestures`/`macros` (ids `<target>-power-shot` / `xbox-<target>-power-output`, re-recording replaces both) — a real discrete gesture+macro, unlike Hustle's plain mapping, so it appears in **Variants…** like any other recorded shot.

## Button mappings: several bindings, one output

All `button` mappings are evaluated together every tick and **OR-ed per output** across every connected hand's latest
sample, so binding one Xbox button from several sources (right `b` and right `sr` → `a`, or one from each hand) works:
it is held while any source is held. (Before, the second mapping's "not pressed" released the first.) A button
mapping's output may also be `{"control": "left_trigger"}` / `"right_trigger"`: full pull while held, for Joy-Con ZL/ZR.

## Stick mappings

`{"type": "stick", "controller": "left", "stick": "right", "deadzone": 0.12, "curve": 1.6, "rotation": "normal"}`:
a radial dead zone (the rest of the travel rescaled to start at 0), then an optional radial `curve` exponent
(default `1.0`, linear). Above 1 small pushes give less output while the rim still reaches full deflection and the
direction is unchanged, which tames a Joy-Con stick's short throw. Keep the game's own stick dead zone low as well,
or the two stack into a dead patch followed by a jump.

## `gyro_aim`: thumbstick + gyro aiming through the right stick

Games read a stick as a camera *rate* behind their own inner dead zone, so raw gyro °/s pushed into a stick
(`gyro_analog`) loses every slow correction inside that dead zone. `gyro_aim` converts both the physical stick and the
gyro into a camera-rate fraction (1 = the game's full-stick turn speed), **adds** them, and hands the game
`anti_deadzone + (1 - anti_deadzone) × rate`, so with the in-game response curve on **Linear** the camera turns at
exactly that rate: the slightest hand movement moves the crosshair. Gyro only contributes while `gate` holds (BotW
bow style: hold ZL to aim) and `gyro_enabled` is on; the stick always works. Releasing the gate drops gyro that tick.

```json
{"id": "aim", "enabled": true, "layer": "default", "output": {"control": "right_stick"},
 "source": {"type": "gyro_aim", "controller": "right",
   "stick": {"controller": "right", "stick": "right", "deadzone": 0.12}, "stick_curve": 1.6,
   "gate": {"controller": "left", "button": "zl"},
   "gyro_enabled": true, "gyro_toggle": {"controller": "right", "button": "home", "hold_ms": 800},
   "yaw": "world", "pitch": "x", "invert_yaw": false, "invert_pitch": false,
   "sensitivity": 1.0, "vertical_scale": 1.0, "full_stick_dps": 180.0, "anti_deadzone": 0.2,
   "tighten_dps": 2.5, "smooth_below_dps": 8.0, "auto_bias": true}}
```

- `sensitivity`: in-game degrees per real degree of hand rotation; only accurate once `full_stick_dps` is measured.
- `full_stick_dps`: the game's camera turn rate at full stick **while aiming**. Mapper → Gyro Aim → **Spin 10 s**
  (hold aim, count the turns; JoyMoCo sets turns × 36).
- `anti_deadzone`: the game's inner stick dead zone, measured end to end (adapter included). **Probe dead zone**
  ramps the right stick 0.01 every 0.5 s; click **Camera moved!** at the first creep.
- `full_stick_dps_pitch`, `anti_deadzone_pitch`: the same two for up/down (unset = the left/right values). Games
  often pitch slower than they yaw, or have a larger vertical dead zone, which makes gyro up/down feel weak or dead.
  **Probe ↕ DZ** measures the vertical dead zone. A pitch speed can't be spun, so tune `full_stick_dps_pitch` by
  feel: a lower number gives more up/down. Mouse output is unaffected by both.
- `yaw: "world"` turns about gravity (accelerometer), so left/right works however the Joy-Con is tilted in the grip;
  `"x"`/`"y"`/`"z"` picks a raw gyro axis instead. `pitch` is a raw gyro axis. `invert_*` flip signs.
- `tighten_dps` scales motion below it down smoothly (tremor, leftover bias); `smooth_below_dps` smooths only motion
  slower than it, so flicks are never delayed. `auto_bias` learns gyro drift while you are *not* aiming.
- `stick` deadzone is the physical Joy-Con drift dead zone; `stick_curve` > 1 softens the stick near center (since
  the in-game curve is Linear). `gyro_toggle` flips `gyro_enabled` after holding that button `hold_ms`; the Mapper
  page's **Gyro on** checkbox does the same. The mapping replaces a separate right-stick `stick` passthrough.
- `hands` (optional): `{"right": {...}, "left": {...}}`. The gyros that aim, primary first, each with grip-specific
  overrides (`pitch`, `invert_yaw`, `invert_pitch`, ...). `pitch` may be a measured local vector `[x, y, z]` instead
  of an axis name; it's projected onto the horizontal plane (gravity) each reading, so pitch stays pitch with a canted
  wrist. With `two_hand` on, hands whose rates agree within `two_hand_tolerance` (a rigid rifle grip, where both
  Joy-Cons turn by the same angle) are averaged; a free off-hand is ignored. Optional; one hand is usually enough.
- **Don't guess axes: run Take Lab → Guided aim calibration** (~45 s, on-screen prompts, a rumble per step, nothing
  to press). It records you pointing the right Joy-Con at the screen center, right edge and top edge, then writes
  `pitch` (measured vector), `invert_yaw`, a starting `sensitivity` (from how far your hand turns to reach the screen
  edge) and `tighten_dps` (from your resting tremor) into the profile's gyro_aim mapping, plus `aim_calibration`
  (the take file and measurements). Save the profile afterwards.
- `output`: `"stick"` (default: the virtual Xbox right stick, for the game), `"mouse_desktop"` (a proving ground:
  the same aim pipeline places the Windows cursor exactly, unaffected by pointer acceleration; with a calibrated
  sensitivity, pointing at a screen edge puts the cursor on that edge, and pointing past it parks the cursor there
  without losing your place), or `"mouse_game"` (relative mouse moves, for PC games). In the mouse modes the pad's
  right stick stays neutral, the physical stick moves the cursor at `mouse.stick_px_s` (default 1500 px/s), and
  `mouse.clicks` (default right `zr` = left click, right `shoulder` = right click) click. `mouse.px_per_deg`
  overrides the default pixels per camera degree (half the screen width / 25°). The Gyro Aim bar's **Output** picks it.
- **Dual aim (stick + mouse):** add a second gyro_aim with a mouse `output`, its own `gate` and no `stick`. While
  another gyro_aim drives the same right stick for the game, the mouse one leaves the pad's stick alone, moves the
  cursor only while its gate is held (your real mouse works otherwise), and clicks only while its gate is held (so
  ZR never clicks into the game). The GTA VI profile's `aim-mouse` uses the right Joy-Con's `sl` rail; its
  `sensitivity` is separate from the stick aim's.
- Guided calibration takes the **median** sweep (one hesitant sweep can't skew it) and also sets `vertical_scale`
  (16:9 screen × right-edge angle / top-edge angle) so pointing at the top edge reaches the top edge.

## `imu_wheel`: the Joy-Cons as a steering wheel

Hold the `gate` button and turn both Joy-Cons like a wheel: the wheel angle drives Xbox left-stick **X** (left-stick Y
keeps coming from wherever it did). Let go and left-stick X goes straight back to the Joy-Con stick / rig. Steering is
an angle, so it is measured against **gravity** (level = straight ahead, never drifts, no recentering) with the gyro,
integrated about the measured wheel axis, keeping fast turns crisp (`gravity_blend` per reading pulls it back onto the
gravity angle). A wheel is rigid, so calibrated hands are averaged. While a wheel steers, `gyro_aim` stays off (ZL is
the brake when driving), and the engine's `wheel_active` flag marks the driving context.

```json
{"id": "wheel", "enabled": true, "layer": "default", "output": {"control": "left_stick"},
 "source": {"type": "imu_wheel", "gate": {"controller": "right", "button": "sr"},
   "hands": {"right": {"axis": [0, 0, 1], "level": [0, 0.97, -0.24], "bias": [0.6, -0.3, 0.1]},
             "left": {"axis": [-1, 0, 0], "level": [0, -0.24, -0.97], "bias": [-0.2, 0.4, 0.0]}},
   "full_lock_deg": 80, "deadzone_deg": 1.5, "response_curve": 1.0, "gravity_blend": 0.05}}
```

Don't write `hands`/`gate` by hand: **Take Lab → Guided wheel calibration** (~33 s, prompts + rumble, hold your wheel
button throughout) measures each hand's wheel axis (signed so turning right is +), level gravity and bias, your
comfortable lock each way (`full_lock_deg` = 90% of it), whether both hands turned together, and which button you
held (any name: a rail, or a rail remapped to zl/zr). It warns if that button is also an ordinary binding. The Mapper
page's Joy-Con Wheel bar switches it on/off, edits Full lock and shows the live angle and stick value.

## `imu_walk`: walking with pocket Joy-Cons

```json
{"id": "walk", "source": {"type": "imu_walk", "gate": {"controller": "right", "button": "zl"},
  "legs": {"left_leg": {"bias": [0.8, -0.5, 0.3], "sign": -1.0}, "right_leg": {"bias": [-0.4, 0.6, -0.7], "sign": -1.0}},
  "floor_dps": 12.0, "brisk_dps": 190.0, "pace": 1.0},
 "output": {"control": "left_stick"}}
```

While the gate is held, the stick direction is the body turn since the press (each leg's gyro about its tracked
gravity, × `sign` so a right turn is +, both legs averaged, smoothed by `heading_smooth_s`, default 0.2). How far it's
pushed comes from the thigh swing (gyro not about gravity), as an envelope (`attack_s` 0.12, `release_s` 0.4): `floor_dps`
and below = 0, `brisk_dps × pace` = full, `response_curve` exponent between. The result is added to the plain left
stick and clamped to the rim. `bias` is learned again while standing with the gate released (`auto_bias`).
**Take Lab → Guided walk setup** measures everything except `pace` (Mapper → Walk mode slider).

**Take Lab → Guided walk setup: march & turn** adds per-leg keys, each checked against known directions:
`up` (gravity standing, sensor frame) + `lateral` (the thigh's swing axis) + `g_norm` switch that leg to the
*thigh model*: "up" may only tilt about `lateral` (lift angle from the gyro, eased toward the accelerometer only
when it reads ~1 g). `leak` [3] is subtracted as `leak·ω` from the turn rate (fitted on the straight march), `gain`
scales the turn rate, and `weight` weights the legs in the average. The quick setup writes plain `bias` + `sign`
(classic model).

Heading helpers, all off by default (Mapper → Walk mode → *Keep straight*; **Take Lab → Walk straight test** scores each
on your own 45 s march in place and keeps the scores in `walk_straight_test`, changing nothing):

| key | default | what it does |
|---|---|---|
| `straight_deadband_deg` | 0 | within ±N° of the latched forward the stick points dead ahead; outside, rescaled so 90° stays 90° (checkbox: 8) |
| `straight_pull_dps` | 0 | inside that band, ease the drift back to straight at this °/s (checkbox: 2) |
| `stride_heading` | false | while walking, the direction moves once per full left+right stride, to that stride's average (`stride_timeout_s` 2.5) |
| `still_rezero_s` | 0 | both pockets still this long, even with the button held: each leg's gyro bias = its resting average (checkbox: 1) |
| `direction` | `"legs"` | `"latched"` = throttle only (legs set the push, direction stays forward; turn with the camera); `"hand"` = the `heading_hand` Joy-Con's turn (`hand_sign` -1) |

Command line, on any straight-test take: `python -m joymoco.walk_straight_test <take.json> [profile.json]`.

## Guided motions (`guided_motion` gestures)

**Take Lab → Motions** trains a gated motion from cued reps instead of one take. You hold the gate button for the
whole session (it's detected, whatever it's called); a strong buzz means "do it now". Each variant gets several
reps, then a "move like normal play without doing it" stretch. For each hand in a variant it picks the one sensor
axis (gyro or accel, as the engine sees it after the profile's calibration and filter) that best separates your reps
from everything else, and puts the threshold in the gap. It then **replays the whole session through the engine**:
every rep must fire exactly one tap and normal movement none, or it isn't accepted and tells you why.

Each variant becomes an ordinary staged gesture (`press <gate>` then the motion, re-arming while the gate stays
held, no timeout) tagged `guided_motion`, firing the macro `motion-<button>-tap`, an explicit 80 ms tap so it never
turns into the game's "hold" action. Retraining replaces that card's gestures. A plain binding on the gate button is
switched off (`enabled: false`), since it would press its Xbox button on every press.
