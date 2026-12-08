# JoyMoCo haptic mixer

Open **Haptic mixer…** from the mapping page. The library contains 38 starting presets with miniature amplitude previews: light clicks, impacts, alerts, feedback, textures and rhythms.

1. Pick a preset, click Duplicate to make a variation, or New effect to start fresh.
2. Name it and choose the controller route. The route field also accepts combinations such as `left+right_leg`.
3. Use the quick builder for repeated pulses, or select individual sequence rows and edit intensity (0–1), duration, gap and route. Click Apply pulse to commit a row edit. Add, remove or reorder pulses to shape a sequence.
4. Test draft plays the edited sequence. The plot shows commanded intensity over time, not physical motor frequency. Hardware and global rumble scaling affect the feel.
5. Save effect writes the shared library and immediately refreshes the active profile's effect options. Save the profile to retain assignments. Custom library effects are available when other profiles load; existing profile definitions are preserved.

Custom effects are stored in `profiles/rumble-library.json`. Shaped effects retain their individual steps when edited. An effect supports up to 32 pulses and 15 seconds total duration.

Validation: preset generation, input limits, waveform timing, shared-library round trips, profile seeding, edited-draft playback/save and sequential pulse playback. Native window layout and physical controller feel still need a live check.
