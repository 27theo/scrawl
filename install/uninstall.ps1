<#
.SYNOPSIS
    Stops scrawl and removes its scheduled task. Leaves your music, the venv and
    %LOCALAPPDATA%\scrawl (job history, log, token) in place.
#>
param([string]$TaskName = "scrawl")
$ErrorActionPreference = "Stop"

if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "Removed scheduled task '$TaskName'."
} else {
    Write-Host "No scheduled task named '$TaskName'."
}
