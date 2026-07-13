# Dependencies and licenses

| Component | Purpose | License | Status |
|---|---|---|---|
| Python | Runtime/UI standard library | PSF-2.0 | Required |
| SDL 3.4.10 x64 | Joy-Con HIDAPI, sensors, hot-plug, rumble | Zlib | Official runtime DLL included; release archive SHA-256 `86e779617c6c2d4e20716e14a5bd9b1210595d62b88a05fed1ccd7fd53c902f9` |
| vgamepad | Python virtual-gamepad binding | MIT | Optional |
| ViGEmBus 1.22 | Virtual Xbox 360 kernel driver | BSD-3-Clause | Optional, retired upstream |
| pytest | Tests | MIT | Development only |

ViGEmBus was archived in November 2023. Existing installations still work, but it receives no fixes and its old updater has a documented domain-security warning. JoyMoCo does not bundle a driver or updater. The virtual-gamepad boundary exists specifically to permit migration.
