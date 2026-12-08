# Basic user guide

Connect one to four raw Joy-Cons, or supply motion-capable DS4/DS5/Switch Pro streams. Launch JoyMoCo and assign each enumerated serial explicitly to Left, Right, Left leg, or Right leg on Devices; assignments are saved with the profile. Devices auto-assigns the first left/right Joy-Con it sees to the hand slot and a second Joy-Con of the same handedness to the matching leg slot, so pairing order stays consistent without manual setup — override any slot from the dropdown when needed. A single unassigned motion controller appears as `primary`. On Calibration, hold every connected controller still and run the two-second gyro/neutral capture, verify axes by moving each controller, and save. Quick recenter updates neutral orientation without re-estimating gyro bias. Use the Mapper surface while authoring motion conditions, combinations, Xbox outputs, and macros. Test output with Windows `joy.cpl` before launching a game. Profiles belong to users and are not built into the engine around any particular game.

Each Xbox action can have multiple recorded variants. Select **Record variant** on an action, perform the motion on whichever connected controller(s) should trigger it — hand, leg, or any combination — and name that recording; the recorder analyzes every controller that moved during capture. Use **Variants...** beside the action to rename, enable, delete, or assign a different recognition-rumble effect and left/right/both destination to every variant. Recognition feedback belongs to the variant that actually fired, not merely to the shared Xbox output.

Enable **Use physical left stick as Xbox left stick** for direct left-stick passthrough. This is independent of action variants and motion recording. Right-stick recipes remain available for user-authored motions and sequences without imposing a game-specific policy.

For a single Switch Pro/DS4-style motion stream, select the Cyberpunk profile or open **Gyro Steering…**. Hold Capture for half a second to toggle tilt steering; two pulses mean on and one longer pulse means off. Each activation recenters at the controller's current angle. Verify which orientation axis behaves like wheel roll on Devices and change the configured axis/inversion if necessary.

## Aiming with the Joy-Con (gyro_aim)

Aiming works like the bow in Breath of the Wild: hold the aim button (ZL in the GTA VI profile) and point the right
Joy-Con; the right stick still aims too, so use either or both. The **Gyro on** checkbox on the Mapper page (or holding
the profile's toggle button, e.g. HOME for 0.8 s) turns the gyro part off while keeping the stick.

**Choosing the aim button:** the Gyro Aim bar's **Hold** list picks which button turns the gyro on while held: any of
ZL, ZR, L, R, SL, SR, Capture or Home on either Joy-Con. Choose **always (no button)** for gyro that's always on.
A profile without gyro aim shows an **Add gyro aim** button. It starts with left ZL, and turns off the profile's plain
right-stick mapping, because gyro aim already includes the stick. Then run the guided aim calibration below and
**Save**.

Calibrate once per profile with **Take Lab → Guided aim calibration**: about 45 seconds, nothing to press. A big
prompt tells you each step and the right Joy-Con rumbles when the step changes: point at the screen center, slowly
aim to the right edge and back, up to the top edge and back (three times), hold steady. JoyMoCo measures how *you*
point, writes it into the aim mapping and marks the profile unsaved; **Save** to keep it. If it says "not accepted",
it tells you why (usually: moved too little); just run it again.

Prove it on the desktop before the game: set the Gyro Aim bar's **Output** to **Mouse (desktop test)**, hold ZL and
point. The cursor should land where you point (screen edge = screen edge), stay put when you hold still, and come
back to the same spot when you return; ZR clicks. Switch Output back to **Stick (game)** before playing.

Then, once, in the game (with the in-game response curve on **Linear**): on the Mapper page's Gyro Aim bar, hold aim
and click **Probe dead zone**, clicking again the moment the camera starts to creep; then **Spin 10 s** while aiming
and type how many full turns the camera made. Tune **Sensitivity** by feel afterwards.

## Steering with the Joy-Cons (imu_wheel)

Hold both Joy-Cons like a steering wheel facing the screen, hold your wheel button (a spare one: a rail button, or a
rail you remapped in Switch2Connect) and turn: the wheel steers. Let go and the left stick steers again. Calibrate once
with **Take Lab → Guided wheel calibration**: hold the wheel button the whole time and follow the prompts (level,
full right lock and back, full left lock and back, twice). Then check the Mapper page's **Joy-Con Wheel** bar: holding
the button should show STEERING with the angle following your turn, and level should read about 0°. Windows'
`joy.cpl` shows the virtual pad's X axis moving too. While steering, gyro aim stays off so braking with ZL never
swings the camera.

## Walk mode (pocket Joy-Cons, imu_walk)

With a Joy-Con in each front pocket (assigned to the left/right leg slots in Devices), hold your walk button and
walk: the way you faced when you pressed it is forward, turning your body turns the stick, and your pace sets how far
it's pushed. At a wall, let go, face open space, hold again. The plain left stick still works on top of it; turning on
the spot never counts as walking. Set it up once with **Take Lab → Guided walk setup** (~42 s): hold the walk button
throughout; the pocket Joy-Cons buzz strongly to start each walk and softly to stop. The setup measures standing still,
your normal walk, your fast walk and a quarter turn right, and creates the walk mapping if the profile has none.
The Mapper page's **Walk mode** bar shows WALKING with how far you've turned and your pace. **Pace to max the stick**:
100% = your fast walk maxes it; lower it to max out at an easier pace.

**For direction you can trust, use Take Lab → Guided walk setup: march & turn (~68 s)** instead of the quick setup
(which has you walk around freely and is only really good for pace). Every step has a known answer: march in place
facing the screen, march fast, a quarter turn right at rest and back, then turn right *while marching* and keep
marching that way. Each pocket's model is fitted and then checked against those answers. The setup compares the
thigh model (the thigh can only tilt about its own swing axis, so strides can't fake turns) with the classic model,
keeps whichever is closest and shows the table. It never refuses you for how you walk (your march defines walking),
and it reports how far each Joy-Con shifted in your pocket: a snug pocket or a strap matters more than anything else. It also switches the Keep straight helpers off. The quick setup is still there ("Guided walk setup (quick)");
running it puts you back on the classic model.

If you drift off straight while walking in place, run **Take Lab → Walk straight test** (~61 s): hold the walk
button facing the screen and march on the spot (a short pause in the middle). It reports, per pocket, the drift
(°/min) and step-to-step heading noise, and for each helper on the Walk bar's **Keep straight** row how far off
straight the stick would have been on that same march. Tick the one(s) it recommends: **Straight band ±8°** (small
wobbles read as dead ahead and drift is eased back), **Turn once per stride**, **Re-zero when I stand still**. Or set
**Direction from** to **latched forward (throttle only)**: your legs only set the speed and you steer with the
camera (in GTA the stick is camera-relative, so that walks wherever you look), or to **right hand Joy-Con**.

**Mouse and stick at once (dual aim):** in the GTA VI profile, ZL/LT still aims the game's stick with the gyro, and
holding the right Joy-Con's **SL** rail points the Windows mouse instead (ZR = left click, R = right click, only
while SL is held), so you can use the PC without switching anything. The Gyro Aim bar shows MOUSE while SL is held.

## Training motions (Take Lab → Motions)

Click a motion (Melee, Jump), then press and hold its gate button for the whole session and follow the screen: on
each strong buzz do the motion (the initial burst, snappy, not a full follow-through), and in the "normal play"
stretch move around naturally without doing it. The result line says how many reps fired in the replay and how many
false fires normal movement caused. Anything less than all reps / zero false fires is rejected with the reason; just
run it again. Save the profile to keep it.

## Take Lab (raw motion takes)

The **Take Lab** tab records everything a controller's IMU reports: every gyro and accelerometer report SDL
delivers, with the controller's own sample clock, plus the mapper's polled samples (buttons, sticks, triggers).
Gestures keep only a trigger threshold; takes keep the whole motion, for analysis and for building motion
models (e.g. the BeamNG Golf swing).

1. Pick a **Category** (drive, half wedge, putt, …), an optional label and notes.
2. Tick the controller(s) to record.
3. **While holding**: press *Arm / Record*, then hold the chosen button (e.g. RIGHT `zl`) for the motion. The
   take starts when the button goes down, includes the *pre-roll* before it, and ends *post-roll* seconds after
   release. With *Stay armed* on you can record take after take without touching the keyboard; a short rumble
   marks the start and the save. **Timed**: counts down, then records a fixed duration.
4. Each take saves to `takes/<profile>/<category>/<date>-<label>.json` and appears in the list. Select one to
   plot gyro X/Y/Z, |ω| and acceleration with the trigger markers, and to see its report rate, gaps, repeated
   reports, peaks, the dominant axis and possible gyro saturation (flat tops).

The status line shows the live raw report rate per controller. If it says no SDL sensor events are arriving,
takes contain only the polled samples (`"source": "polled-only"`).

Take file (`"format": "joymoco.rawtake"`, version 1): `imu.<hand>.gyro_dps` / `accel_g` are column arrays
`t_ms` (host clock, ms from the take start), `hw_ms` (controller clock, or null), `x`, `y`, `z`;
`polled.<hand>` holds the polled samples; `markers_ms` has `trigger_down`, `trigger_up` and `end`; `stats` is
the analysis shown in the tab.

### Guided IMU calibration

In the Take Lab, pick a controller and press **Start guided calibration** (about 45 s). Follow the prompts:
lay the Joy-Con flat, then slowly roll it onto its long side, stand it on its end and lay it flat again, twice,
keeping your hands off during each "keep it still" step (a beep marks every step; a light rumble means turn).

From the recorded take, JoyMoCo fits each gyro axis's true scale, the gyro bias and the accelerometer scale. It
uses gravity as the reference: between two rest poses the corrected gyro must turn the first gravity direction
onto the second. Slow turns keep dropped reports from mattering. The result is accepted only if the turns then
agree with gravity within 3° RMS and every axis turned at least 60°. Otherwise it says why, and you can try again.

Accepted results go to `takes/<profile>/imu-calibration.json` (true rate = (reading − bias) × scale per axis;
acceleration in g = reading × accel scale). The calibration take is kept under `calibration/`, and every later
take stores the calibration in force under `imu_calibration`. The mapper itself does not apply it.
