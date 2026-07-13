$ErrorActionPreference = "Stop"
$cli = "C:\Program Files\Nefarius Software Solutions\HidHide\x64\HidHideCLI.exe"
$root = Split-Path -Parent $PSScriptRoot

& $cli --app-list 2>&1 | Set-Content -Encoding utf8 (Join-Path $root "hidhide-apps.txt")
& $cli --dev-list 2>&1 | Set-Content -Encoding utf8 (Join-Path $root "hidhide-devices.txt")
& $cli --dev-gaming 2>&1 | Set-Content -Encoding utf8 (Join-Path $root "hidhide-gaming-devices.txt")
& $cli --cloak-state 2>&1 | Set-Content -Encoding utf8 (Join-Path $root "hidhide-cloak-state.txt")
& $cli --inv-state 2>&1 | Set-Content -Encoding utf8 (Join-Path $root "hidhide-inverse-state.txt")
& $cli --help 2>&1 | Set-Content -Encoding utf8 (Join-Path $root "hidhide-help.txt")
