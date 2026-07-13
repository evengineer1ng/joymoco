# Delivery status

Phase 1 includes an SDL3 real-hardware adapter for individual left/right Joy-Cons and a single streamed DS4/DS5/Switch Pro assigned as `primary`. It provides 200 Hz polling, sticks, buttons, gyro, accelerometer, complementary-filter orientation, battery, hot reconnect, disconnect reset, and rumble output. There is no simulated-controller runtime mode.

The optional vgamepad backend now registers its virtual Xbox feedback callback and routes large/small motor requests asynchronously to left/right Joy-Cons. Mapper pulses use a separate command source and share only the bounded haptic worker.

Not yet complete: testing the SDL3 adapter and rumble bridge against the user's physical Joy-Cons, the full AntiMicro-style visual mapping editor, game detection, and packaging. These are not represented as verified. No game-specific profile is shipped or privileged by the engine.
