$ErrorActionPreference = "Stop"
$cli = "C:\Program Files\Nefarius Software Solutions\HidHide\x64\HidHideCLI.exe"
$root = Split-Path -Parent $PSScriptRoot

try {
    $catalogText = (& $cli --dev-gaming 2>&1) -join "`n"
    $catalog = $catalogText | ConvertFrom-Json
    $paths = foreach ($group in $catalog) {
        foreach ($device in $group.devices) {
            $instance = [string]$device.deviceInstancePath
            $base = [string]$device.baseContainerDeviceInstancePath
            $product = [string]$device.product
            $vendor = [string]$device.vendor
            # VHF/WinUHid pads (e.g. Switch2Connect's DS4s) report as "Microsoft HID VHF Driver" with no
            # VID in the instance path; only the PnP hardware IDs carry the real VID_054C&PID_05C4.
            $hardwareIds = (Get-PnpDeviceProperty -InstanceId $instance -KeyName 'DEVPKEY_Device_HardwareIds' -ErrorAction SilentlyContinue).Data -join ' '
            $identity = "$instance $base $product $vendor $hardwareIds"
            $isNintendoInput = $identity -match 'VID[_&]?(?:0002)?057[eE].*PID[_&]?(?:0002)?200[679]' -or
                ($vendor -match 'Nintendo' -and $product -match 'Joy-Con|Pro Controller')
            # Artemis/Apollo carries motion as a DS4-shaped ViGEm device. Hide that upstream pad from
            # games while JoyMoCo (allow-listed separately) reads its IMU and emits the one Xbox pad the
            # game should see. Never select Microsoft's 045E Xbox identity: that can be JoyMoCo output.
            $isMotionDs4 = $identity -match 'VID[_&]?(?:0002)?054[cC].*PID[_&]?(?:0002)?(05[cC]4|09[cC][cC]|0[cC][eE]6)' -or
                ($vendor -match 'Sony' -and $product -match 'Wireless Controller|DualShock|DualSense')
            $isJoyMoCoOutput = $identity -match 'VID[_&]?(?:0002)?045[eE]' -or $product -match 'Xbox 360 Controller'
            if (($isNintendoInput -or $isMotionDs4) -and -not $isJoyMoCoOutput) {
                $instance
                if ($base) { $base }
            }
        }
    }
    $paths = @($paths | Sort-Object -Unique)
    if ($paths.Count -eq 0) {
        "Waiting $(Get-Date -Format o): no active Nintendo or DS4 motion input interfaces." |
            Set-Content -Encoding utf8 (Join-Path $root "hidhide-sync.log")
        exit 0
    }

    $hiddenText = (& $cli --dev-list 2>&1) -join "`n"
    $hiddenPaths = @([regex]::Matches($hiddenText, '(?im)^--dev-hide "([^"]+)"$') | ForEach-Object { $_.Groups[1].Value })
    $newPaths = @($paths | Where-Object { $hiddenPaths -notcontains $_ })
    if ($newPaths.Count) {
        $arguments = @()
        foreach ($path in $newPaths) { $arguments += @('--dev-hide', $path) }
        $arguments += @('--inv-off', '--cloak-on')
        & $cli @arguments
        @("Updated $(Get-Date -Format o)", $newPaths) | Set-Content -Encoding utf8 (Join-Path $root "hidhide-sync.log")
    } else {
        "Unchanged $(Get-Date -Format o): active motion input interfaces are already hidden." |
            Set-Content -Encoding utf8 (Join-Path $root "hidhide-sync.log")
    }
} catch {
    @("FAILED $(Get-Date -Format o)", $_.Exception.Message, $_.ScriptStackTrace) |
        Set-Content -Encoding utf8 (Join-Path $root "hidhide-sync.log")
    exit 1
}
