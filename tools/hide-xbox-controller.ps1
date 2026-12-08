$ErrorActionPreference = "Stop"
$cli = "C:\Program Files\Nefarius Software Solutions\HidHide\x64\HidHideCLI.exe"
$root = Split-Path -Parent $PSScriptRoot

$catalogText = (& $cli --dev-gaming 2>&1) -join "`n"
$catalog = $catalogText | ConvertFrom-Json

$targets = foreach ($group in $catalog) {
    foreach ($device in $group.devices) {
        $base = [string]$device.baseContainerDeviceInstancePath
        $instance = [string]$device.deviceInstancePath
        $product = [string]$device.product
        # Only match a device sitting on a real USB or Bluetooth bus - that's what makes it physical
        # hardware. JoyMoCo's own ViGEmBus virtual Xbox 360 pad (what FC26 is *supposed* to read once
        # this runs) enumerates on a software bus instead and must never match here, or hiding it would
        # blind every game to JoyMoCo's output right along with the real controller.
        $looksLikeXbox = $product -match 'XBOX' -or $instance -match 'VID_045E'
        $physicalBus = $base -match '^(USB|BTHENUM)\\'
        if ($looksLikeXbox -and $physicalBus) {
            [pscustomobject]@{ Product = $product; Instance = $instance; Base = $base }
        }
    }
}

if (-not $targets) {
    Write-Output "No physically-connected Xbox-compatible controller was found in --dev-gaming. Nothing hidden."
    Write-Output "Make sure the Series X controller is connected (and JoyMoCo is NOT required to be running for this step), then re-run."
    exit 0
}

Write-Output "Identified as real hardware (will be hidden from every app except JoyMoCo/HidHideCLI):"
$targets | Format-Table -AutoSize | Out-String | Write-Output

$paths = @($targets.Instance) + @($targets.Base) | Where-Object { $_ } | Sort-Object -Unique
$arguments = @()
foreach ($path in $paths) { $arguments += @('--dev-hide', $path) }
$arguments += @('--inv-off', '--cloak-on')
& $cli @arguments

& $cli --dev-list 2>&1 | Set-Content -Encoding utf8 (Join-Path $root "hidhide-devices.txt")
& $cli --dev-gaming 2>&1 | Set-Content -Encoding utf8 (Join-Path $root "hidhide-gaming-devices.txt")
& $cli --cloak-state 2>&1 | Set-Content -Encoding utf8 (Join-Path $root "hidhide-cloak-state.txt")
& $cli --inv-state 2>&1 | Set-Content -Encoding utf8 (Join-Path $root "hidhide-inverse-state.txt")

Write-Output "Done. The real controller is now hidden from FC26 and everything else except JoyMoCo."
Write-Output "Launch JoyMoCo (it's on HidHide's allowed-apps list) so it can still read the real pad and re-emit merged input via its own virtual Xbox 360 controller."
