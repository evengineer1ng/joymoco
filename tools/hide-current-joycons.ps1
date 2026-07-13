$ErrorActionPreference = "Stop"
$cli = "C:\Program Files\Nefarius Software Solutions\HidHide\x64\HidHideCLI.exe"
$root = Split-Path -Parent $PSScriptRoot
$left = 'HID\{00001124-0000-1000-8000-00805f9b34fb}_VID&0002057e_PID&2006\5&18747870&5&0000'
$right = 'HID\{00001124-0000-1000-8000-00805f9b34fb}_VID&0002057e_PID&2007\5&113a486c&5&0000'

& $cli --dev-hide $left --dev-hide $right --inv-off --cloak-on
& $cli --dev-list 2>&1 | Set-Content -Encoding utf8 (Join-Path $root "hidhide-devices.txt")
