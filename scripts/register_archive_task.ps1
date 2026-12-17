<#
Registers a Windows scheduled task that archives TSM's AppData.lua every 30 minutes,
so syncs are kept even when you are not running any command.

Run once from PowerShell (no admin needed, it runs as you, only while you are logged on):
    powershell -ExecutionPolicy Bypass -File scripts\register_archive_task.ps1

Remove it later with:
    Unregister-ScheduledTask -TaskName "TSM Advisor archive" -Confirm:$false
#>
param(
    [string]$TaskName = "TSM Advisor archive",
    [int]$EveryMinutes = 30,
    [string]$Python = ""
)

$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot

if (-not $Python) {
    # Prefer pythonw so no console window flashes every half hour.
    $cmd = Get-Command pythonw.exe -ErrorAction SilentlyContinue
    if (-not $cmd) { $cmd = Get-Command python.exe -ErrorAction SilentlyContinue }
    if (-not $cmd) { throw "Python not found on PATH. Pass -Python C:\path\to\pythonw.exe" }
    $Python = $cmd.Source
}

$logDir = Join-Path $repo "data"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

$action = New-ScheduledTaskAction -Execute $Python `
    -Argument "-m tsmadv archive --quiet" `
    -WorkingDirectory $repo
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes $EveryMinutes)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -DontStopIfGoingOnBatteries `
    -AllowStartIfOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 10) -MultipleInstances IgnoreNew

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Description "Archives new TSM AppData.lua datasets into market.db" -Force | Out-Null

Write-Host "Registered '$TaskName': every $EveryMinutes min, $Python -m tsmadv archive --quiet (in $repo)"
Write-Host "Check it with: python -m tsmadv archive-status"
