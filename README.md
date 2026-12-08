# JoyMoCo

**Motion controls for any PC game, using Joy-Cons.** JoyMoCo reads Joy-Cons (and other gyro controllers) on
Windows and turns real movements into a virtual Xbox 360 controller and/or your mouse: swing to slash, flick to
jump, point to aim, march in place to walk.

> **Early release.** This works well enough that I play games with it, but it's rough around the edges.
> It's been tested on one person's hardware. Setup is manual, and the UI is dense and built for function, not
> looks. I'd like to redesign the presentation, but I haven't yet and may or may not find the time. Bug reports
> and feedback are welcome.

## What it can do today

- **Gyro aim.** Hold the button of your choice (ZL by default, or always on) and the Joy-Con aims the right stick,
  so it works in any game that takes a controller. You can also aim the **mouse cursor**, including with a different gate button at the same
  time, so the PC stays usable without putting the Joy-Cons down. Guided aim calibration included.
- **Walking with your legs.** Put a Joy-Con in each pocket, hold a button, and march in place. The left stick
  moves with your pace; standing still stops you. Start, stop and speed work well. Direction from your body is
  experimental (see below).
- **Motions to buttons.** Record a motion a few times in a guided session and it fires an Xbox button. A motion can
  be **gated** by a button (hold Y + jab = melee), so everyday movement never fires anything, or ungated. One
  button can have several recorded variants (right jab, left jab, two-hand shove).
- **Mix with normal controls and rigs.** Sticks and buttons pass straight through. A wheel, pedals, button box or
  Xbox pad can join the same profile as one virtual controller.
- **Rumble** goes back to the Joy-Cons from the game, and as feedback when a motion is recognized.

I've used it for sword slashes in *Breath of the Wild*, for basketball, baseball and football controls, and most
recently for left-stick walking in *GTA* by marching in place with Joy-Cons in my pockets. The example profiles in [`profiles/`](profiles/) are my real setups. Treat them as starting points: they
include my calibration and controller assignments.

## What it can't do (yet)

- **Windows only.** There's no installer: you run it from source with Python (steps below).
- **Walking direction from the body isn't reliable.** A Joy-Con that can shift in a loose pocket drifts the
  heading. Use the walk for forward/stop/speed and steer with the stick or camera. A snug pocket or a thigh strap
  helps a lot.
- **No per-game auto-switching.** You pick the profile.
- **HD rumble is approximated.**
- **Virtual Xbox output depends on ViGEmBus**, which is retired upstream. It still works, but it's no longer
  maintained.
- **Not for online games with anti-cheat.** Some anti-cheat systems flag virtual controllers and device-hiding
  drivers. Use it at your own risk there.

## How it was made

JoyMoCo was built with AI (Claude), over months of iterative testing by me, a human, with real Joy-Cons in real
games. The AI wrote most of the code. I designed the features, tested every change on hardware, and decided what
stayed. There's a test suite (`python -m pytest`), but the real verification was playing.

## Requirements

- Windows 10 or 11, and Python 3.11 to 3.13.
- [ViGEmBus](https://github.com/nefarius/ViGEmBus/releases) (final release) for the virtual Xbox controller. Reboot
  after installing it.
- Controllers: original Joy-Cons paired over Bluetooth, or any motion controller that Windows sees as a DS4, DS5 or
  Switch Pro. I use Switch 2 Joy-Cons through *Switch2Connect*, which presents them as DS4s. You can use up to
  four Joy-Cons: two in your hands and two in your pockets.
- Optional: [HidHide](https://github.com/nefarius/HidHide), so a game sees only the virtual pad and not your
  physical controllers too.

## Quick start

```powershell
git clone https://github.com/evengineer1ng/joymoco.git
cd joymoco
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -e ".[windows]"
joymoco --virtual
```

1. **Devices:** check that your controllers show up and are assigned to Left, Right, Left leg and Right leg.
2. **Calibration:** set the controllers down still and run calibration.
3. Load an example profile, or use **File → New profile**.
4. For gyro aim, click **Add gyro aim** on the Mapper page if the profile has none, and pick your aim button under
   **Hold**.
5. Use the **Take Lab** guided sessions to record motions or calibrate aim and walk.
6. Check the output in Windows `joy.cpl` before launching a game.

The [user guide](docs/USER_GUIDE.md) covers aim, walk, motion training and the Take Lab in detail.

## The idea

JoyMoCo turns **the real action** into the controller input that performs it in the game, so you *do* the thing
instead of pressing for it: swing the right Joy-Con like a sword and the game gets the slash button; press the jump
button and flick both hands up, and the game gets Jump. It is **selective**, not "everything is a motion":

- **Plain stays plain.** The left stick is the left stick. Movement, menus and anything that doesn't have a natural
  physical action stay as ordinary buttons/sticks.
- **A motion is usually gated by a button.** The button says *what* you mean, the motion is the action itself:
  melee = Joy-Con Y (Xbox X) + a jab from either hand; jump = Joy-Con B (Xbox A) + both hands flicking up. The gate
  stops everyday hand movement from firing anything.
- **One action, several ways (variants).** Melee can be a right jab, a left jab, or a two-handed shove; each recorded
  variant fires the same Xbox button. Several bindings of one button never cancel each other.
- **Aiming is a pose, not a stick.** Hold the aim button and point the Joy-Con(s) the way you'd hold that weapon (a
  pistol in the right hand, a rifle with the left hand forward and the right hand back) and the crosshair follows,
  like aiming the bow in Breath of the Wild. The right stick still aims too, so you can use either or both
  (`gyro_aim` in [PROFILE_FORMAT.md](docs/PROFILE_FORMAT.md)).
- **Rigs fit in too.** A wheel, pedals or an Xbox pad can join the same profile (`rig`, `merge_with_joycons`) for the
  parts of a game you'd rather drive than act out.

**Recording tip for new users:** record the **initial burst** of a motion, not the whole follow-through. Snap the
jab, the flick, the start of the swing, then stop. That's the part you'll naturally repeat identically mid-game, it
fires sooner, and it gives cleaner thresholds than a big theatrical full motion you won't reproduce under pressure.


## Safety

The engine neutralizes every button, stick, and trigger when the app closes, a macro is cancelled, or processing throws. The Devices page also has an emergency-reset button.

## Creating profiles

Use **File → New profile** to create an empty game-agnostic profile. The single Mapper surface provides ordinary forms for controller inputs, sensor conditions, thresholds, timing, Xbox buttons, and saved actions. It also supports adding, duplicating, editing, and deleting entries. Edits take effect immediately and are written only when you choose Save or Save as. JSON is an internal export format, not a required user workflow.

The normal workflow does not require JSON: choose an Xbox output row, enable Motion when needed, press **Record macro**, and perform the controller macro during the fixed four-second capture after the three-second countdown. Calibration likewise gives three seconds to reach the neutral position before collecting two seconds of still data.

See [architecture](docs/ARCHITECTURE.md), [profile specification](docs/PROFILE_FORMAT.md), [user guide](docs/USER_GUIDE.md), [troubleshooting](docs/TROUBLESHOOTING.md), and [dependencies/licenses](docs/DEPENDENCIES.md).

## Racing rigs

With `--virtual`, JoyMoCo also combines raw SDL wheel and pedal devices into its single virtual Xbox controller.
It automatically recognizes device names containing `wheel`, `base`, or `racing` (axis 0 is steering) and `pedal`
(axis 0 is accelerator, axis 1 is brake). Explicit per-profile `rig` settings can override device keys, axes,
calibration, inversion, dead zones, and button assignments; see the profile specification.

## License

MIT, see [LICENSE](LICENSE). SDL3 is included under the zlib license; see [dependencies](docs/DEPENDENCIES.md).
