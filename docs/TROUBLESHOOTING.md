# Troubleshooting

- Pair controllers one at a time with the sync button; remove stale Bluetooth entries if reconnect loops occur.
- If live sensor values are absent, confirm SDL enhanced reports and close software that has exclusive HID access.
- If no Xbox controller appears in `joy.cpl`, install the final official ViGEmBus driver and the `windows` extra. Reboot after driver installation.
- If a game sees duplicate inputs, the physical Joy-Cons may also be visible. Use device hiding only when necessary and never to bypass anti-cheat.
- Recalibrate after changing grip. Increase dead zone or reduce filter alpha for noise; increase alpha for lower perceived delay.
- If rumble fails, export the Debug log. HD Rumble is approximated and hardware rumble is not complete in this checkpoint.
- Press Emergency reset if an output appears stuck. Disconnects, exceptions, profile switches, and shutdown should invoke the same reset automatically.
