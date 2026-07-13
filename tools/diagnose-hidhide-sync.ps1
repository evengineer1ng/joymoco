$root = Split-Path -Parent $PSScriptRoot
$sync = Join-Path $PSScriptRoot "sync-hidhide-joycons.ps1"
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File $sync
$code = $LASTEXITCODE
Export-ScheduledTask -TaskName "JoyMoCo-HidHide-Sync" | Set-Content -Encoding utf8 (Join-Path $root "hidhide-task.xml")
"syncExit=$code`nidentity=$([System.Security.Principal.WindowsIdentity]::GetCurrent().Name)" |
    Set-Content -Encoding utf8 (Join-Path $root "hidhide-task-diagnostic.txt")
