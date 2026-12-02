<#
.SYNOPSIS
    Installs or updates scrawl for the current user and (re)starts it.

.DESCRIPTION
    Safe to re-run: use it after a `git pull` to update the service and its packages.
      1. Creates/updates .venv in the repo and installs requirements.txt (latest versions).
      2. Registers a scheduled task "scrawl" that starts the service hidden at log on,
         restarting it if it stops unexpectedly.
      3. Restarts the task and prints the token for the userscripts.
    No admin rights needed.
#>
[CmdletBinding()]
param(
    [string]$Python = "py -3",
    [string]$TaskName = "scrawl"
)
$ErrorActionPreference = "Stop"

$repo = Split-Path -Parent $PSScriptRoot
$venv = Join-Path $repo ".venv"
$pyw = Join-Path $venv "Scripts\pythonw.exe"
$py = Join-Path $venv "Scripts\python.exe"

if (-not (Test-Path $py)) {
    Write-Host "Creating virtual environment..."
    $parts = $Python -split " "
    & $parts[0] @($parts | Select-Object -Skip 1) -m venv $venv
    if ($LASTEXITCODE) { throw "Could not create venv. Is Python 3.11+ installed?" }
}

& $py -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)"
if ($LASTEXITCODE) { throw "scrawl needs Python 3.11 or newer." }

Write-Host "Installing/updating packages..."
& $py -m pip install --upgrade --disable-pip-version-check --quiet pip
& $py -m pip install --upgrade --disable-pip-version-check --quiet -r (Join-Path $repo "requirements.txt")
if ($LASTEXITCODE) { throw "pip install failed." }

if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) {
    Write-Warning "ffmpeg is not on PATH. Install it with: winget install Gyan.FFmpeg  (then re-run this script)"
}

Write-Host "Registering scheduled task '$TaskName'..."
$action = New-ScheduledTaskAction -Execute $pyw -Argument "-m scrawl" -WorkingDirectory $repo
$trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew -StartWhenAvailable
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Principal $principal -Description "scrawl music download service" -Force | Out-Null

Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
# Give the old process a moment to release the port.
Start-Sleep -Seconds 2
Start-ScheduledTask -TaskName $TaskName

$ok = $false
foreach ($i in 1..15) {
    Start-Sleep -Seconds 1
    try {
        Invoke-RestMethod -Uri "http://127.0.0.1:8765/health" -TimeoutSec 2 | Out-Null
        $ok = $true
        break
    } catch { }
}
if ($ok) { Write-Host "scrawl is running on http://127.0.0.1:8765" -ForegroundColor Green }
else { Write-Warning "scrawl did not answer yet. Check the log: $env:LOCALAPPDATA\scrawl\scrawl.log" }

$token = & $py -m scrawl token
Write-Host ""
Write-Host "Token for the userscripts (Tampermonkey menu > 'Set scrawl token'):"
Write-Host "  $token" -ForegroundColor Cyan
