$root = Split-Path -Parent $PSScriptRoot
Get-ScheduledTaskInfo -TaskName "JoyMoCo-HidHide-Sync" |
    Select-Object LastRunTime, LastTaskResult, NextRunTime |
    ConvertTo-Json | Set-Content -Encoding utf8 (Join-Path $root "hidhide-task-info.json")
