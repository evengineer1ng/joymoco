$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$devices = @(
    'BTHENUM\{00001124-0000-1000-8000-00805F9B34FB}_VID&0002057E_PID&2006\4&14B1F2EC&0&80D2E5E2AE77_C00000000',
    'BTHENUM\{00001124-0000-1000-8000-00805F9B34FB}_VID&0002057E_PID&2007\4&14B1F2EC&0&80D2E5DF92D5_C00000000'
)

$results = foreach ($device in $devices) {
    pnputil.exe /restart-device $device 2>&1
}
$results | Set-Content -Encoding utf8 (Join-Path $root "hidhide-restart-results.txt")
