$ErrorActionPreference = "Stop"
$cli = "C:\Program Files\Nefarius Software Solutions\HidHide\x64\HidHideCLI.exe"
$root = Split-Path -Parent $PSScriptRoot

try {
    $catalogText = (& $cli --dev-gaming 2>&1) -join "`n"
    $catalog = $catalogText | ConvertFrom-Json
    $paths = foreach ($group in $catalog) {
        foreach ($device in $group.devices) {
            $instance = [string]$device.deviceInstancePath
            if ($device.vendor -eq "Nintendo" -and $instance -match 'VID&0002057[eE]_PID&200[67]') {
                $instance
                if ($device.baseContainerDeviceInstancePath) { [string]$device.baseContainerDeviceInstancePath }
            }
        }
    }
    $paths = @($paths | Sort-Object -Unique)
    if ($paths.Count -eq 0) {
        "Waiting $(Get-Date -Format o): no active Joy-Con interfaces." |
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
        "Unchanged $(Get-Date -Format o): active Joy-Con interfaces are already hidden." |
            Set-Content -Encoding utf8 (Join-Path $root "hidhide-sync.log")
    }
} catch {
    @("FAILED $(Get-Date -Format o)", $_.Exception.Message, $_.ScriptStackTrace) |
        Set-Content -Encoding utf8 (Join-Path $root "hidhide-sync.log")
    exit 1
}
