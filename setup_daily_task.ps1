# Registers a Windows scheduled task that runs `beatslide.py auto` at 09:00 and 21:00
# (or as soon as the PC is on, if it was off at that time).
# auto = build new videos from inbox/, upload the ones due soon to the posting service set in
# config.json (Zernio by default), and record what went live.
# The task is called "Beatslide auto-post" unless config.json sets "task_name".
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$py = (Get-Command pythonw -ErrorAction SilentlyContinue).Source
if (-not $py) { $py = (Get-Command python).Source }

$name = "Beatslide auto-post"
$cfgPath = Join-Path $here "config.json"
if (Test-Path $cfgPath) {
    $cfg = Get-Content $cfgPath -Raw | ConvertFrom-Json
    if ($cfg.task_name) { $name = $cfg.task_name }
}

$action = New-ScheduledTaskAction -Execute $py -Argument "`"$here\beatslide.py`" auto" -WorkingDirectory $here
$triggers = @(
    (New-ScheduledTaskTrigger -Daily -At 9:00am),
    (New-ScheduledTaskTrigger -Daily -At 9:00pm)
)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 2)

Register-ScheduledTask -TaskName $name -Action $action -Trigger $triggers `
    -Settings $settings -Force `
    -Description "Beatslide: makes videos from inbox/ and schedules them on TikTok" | Out-Null

Write-Host "Task '$name' registered: runs at 09:00 and 21:00."
Write-Host "Log file: $here\logs\auto.log"
Write-Host "To remove it: Unregister-ScheduledTask -TaskName '$name' -Confirm:`$false"
