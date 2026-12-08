# Rig mapping in JoyMoCo

Open **Mapper → Rig → Xbox**. This view displays existing rig settings directly, including older Mario Kart and HOTAS profiles. The JSON still uses `rig` internally for compatibility; you no longer need to edit it by hand.

- Select a mapping to edit its physical device, input number, Xbox output, calibration endpoints, deadzone, curve and inversion.
- Input numbers in this editor start at 1; legacy JSON numbers start at 0.
- Use New / Apply mapping to add a button, axis or D-pad hat mapping.
- Apply steering updates the steering response immediately. Save the profile to persist changes; Save As creates a game-specific copy.
- Pedal direction and HOTAS throttle inversion are now edited here: select the trigger axis, toggle Invert axis / pedal, then Apply mapping.

## Handheld controller beside the rig

A plain Xbox pad plugged in alongside the wheel shows up in the device list as `gamepad:<serial>`; choose `gamepad:*` as the device instead to match any pad. Its inputs are fixed: axes 1–6 are left X, left Y, right X, right Y, LT, RT; buttons 1–11 are A, B, X, Y, LB, RB, Back, Start, Home, LS, RS; hat 1 is the D-pad. An Xbox axis may be driven by more than one device (wheel and left stick both → `left_x`); each is its own row, and whichever is deflected further wins. The steering panel always edits the wheel's row, never the pad's. **Generic Xbox Rig** ships with every pad control already mapped this way.

## Maximum steering angle

**Full Xbox steering at ±°** specifies rotation from center in each direction. Setting 45 means full left at -45° and full right at +45° (90° total usable travel). It only changes output scaling, not the wheel's physical stops or force feedback.

**Hardware total travel °** must match G HUB. The initial value is 900°; check it before judging sensitivity. Raw min/center/max must reflect the wheel's calibrated full-range readings.

The saved Mario Kart profile and Generic Racing Rig start at ±45°, deadzone 0.015, curve 1.3. These are provisional tuning values; live steering and pedal calibration has not yet been performed. Existing button and pedal bindings were preserved.

- Curve 1: linear.
- Above 1: gentler near center.
- Below 1: more aggressive near center.

The old Mario Kart curve was 0.1 with a 15% deadzone, which caused a large jump when crossing the deadzone. Its original file was backed up before updating steering.
