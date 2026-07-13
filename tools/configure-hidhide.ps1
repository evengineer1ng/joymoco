$ErrorActionPreference = "Stop"
$cli = "C:\Program Files\Nefarius Software Solutions\HidHide\x64\HidHideCLI.exe"
$root = Split-Path -Parent $PSScriptRoot
$venvPython = Join-Path $root ".venv\Scripts\python.exe"
$basePython = "C:\Users\eveng\AppData\Local\Programs\Python\Python313\python.exe"

& $cli --app-reg $venvPython --app-reg $basePython --inv-off --cloak-on
& $cli --app-list 2>&1 | Set-Content -Encoding utf8 (Join-Path $root "hidhide-apps.txt")
& $cli --dev-list 2>&1 | Set-Content -Encoding utf8 (Join-Path $root "hidhide-devices.txt")
& $cli --cloak-state 2>&1 | Set-Content -Encoding utf8 (Join-Path $root "hidhide-cloak-state.txt")
& $cli --inv-state 2>&1 | Set-Content -Encoding utf8 (Join-Path $root "hidhide-inverse-state.txt")
