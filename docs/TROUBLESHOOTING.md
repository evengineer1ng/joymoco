# Troubleshooting

- Pair controllers one at a time with the sync button; remove stale Bluetooth entries if reconnect loops occur.
- If live sensor values are absent, confirm SDL enhanced reports and close software that has exclusive HID access.
- If no Xbox controller appears in `joy.cpl`, install the final official ViGEmBus driver and the `windows` extra. Reboot after driver installation.
- If a game sees duplicate inputs, the physical Joy-Cons may also be visible. Use device hiding only when necessary and never to bypass anti-cheat.
- Recalibrate after changing grip. Increase dead zone or reduce filter alpha for noise; increase alpha for lower perceived delay.
- If rumble fails, export the Debug log. HD Rumble is approximated and hardware rumble is not complete in this checkpoint.
- For Artemis vacation streaming, first confirm the controller gyro changes in Artemis's gamepad-debug page. Enable **Allow use of gamepad motion sensors** and **Emulate gamepad motion sensor support**; configure Apollo for Auto/DS4 with motion-as-DS4 enabled. If Artemis shows the Apollo host offline while Moonlight works, remove/re-add the same public hostname (try `host:47989`, never web-UI port `47990`), force IPv4, and temporarily disable Android Private DNS/VPN filtering.
- Cyberpunk must see only JoyMoCo's virtual Xbox pad. Run the HidHide configuration/sync task after the Artemis DS4 stream exists; the sync matcher excludes Xbox 360 output identities so it cannot cloak JoyMoCo's own output.
- Press Emergency reset if an output appears stuck. Disconnects, exceptions, profile switches, and shutdown should invoke the same reset automatically.
