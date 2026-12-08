# shim + hotas x

Select **shim + hotas x** in JoyMoCo after restarting. It is a copy of `shim.json` with all of its Joy-Con mappings, gestures, macros, assignments and calibration preserved. The original file is unchanged.

Both sources feed the same existing virtual Xbox controller at once. No toggle or automatic switching is required. Buttons are combined; trigger levels use the greater value. For each stick axis the greater absolute deflection wins, with Joy-Cons winning a tie. Centering one source does not cancel the other.

## HOTAS controls

| HOTAS input | Xbox output |
| --- | --- |
| Main stick left/right | Left stick X |
| Main stick forward/back | Left stick Y |
| Twist (axis 3) | Right stick X |
| Separate throttle rocker in 5-axis mode (axis 4) | Right stick Y |
| Throttle (axis 2, verified live) | RT |
| Hat switch | D-pad, including diagonals |
| Buttons 1 / 2 / 3 / 4 | A / B / X / Y |
| Buttons 5 / 6 | LB / RB |
| Buttons 7 / 8 | LT / RT |
| Buttons 9 / 10 | Back / Start |
| Buttons 11 / 12 | Left / right stick click |

This is a general Xbox layout for NMS to interpret using its gamepad settings, not a native NMS HOTAS preset. Main-stick and rudder axis labels assume the hardware's automatic PC preset; only the throttle axis was verified by a guided live movement check.

## Throttle direction

In **Devices → Racing rig**, toggle **Invert HOTAS throttle** if necessary. Pull the throttle fully back and verify the CONTROLLER row shows RT=0. Save the profile after adjusting. Because both devices remain live, leaving the throttle advanced continues to hold RT even while using the Joy-Cons on foot.

Use the HOTAS PC mode and automatic preset. Green HOME LED enables independent 5-axis mode; red HOME LED couples rocker and twist. The HOME/MAPPING/PRESET controls configure the hardware and are not extra Xbox buttons.

Manufacturer manual: https://ts.thrustmaster.com/download/accessories/Manuals/TFHX/T-Flight_Hotas_X_Manual.pdf

## Validation

80 existing tests and 7 focused HOTAS tests pass. Focused checks cover all 12 buttons, hat diagonals, throttle range, simultaneous Joy-Con/HOTAS input, releases, disconnect and emergency reset. The throttle inversion UI was also tested. In-game flight feel and all physical buttons still require your live check.
