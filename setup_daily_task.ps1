# Registers a Windows scheduled task that runs `fable.py auto` at 09:00 and 21:00
# (or as soon as the PC is on, if it was off at that time).
# auto = build new posts from inbox/, schedule them on TikTok via the posting service
# set in config.json (Zernio by default), and record what went live.
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$py = (Get-Command pythonw -ErrorAction SilentlyContinue).Source
if (-not $py) { $py = (Get-Command python).Source }

$action = New-ScheduledTaskAction -Execute $py -Argument "`"$here\fable.py`" auto" -WorkingDirectory $here
$triggers = @(
    (New-ScheduledTaskTrigger -Daily -At 9:00am),
    (New-ScheduledTaskTrigger -Daily -At 9:00pm)
)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 2)

Register-ScheduledTask -TaskName "fablevibez auto-post" -Action $action -Trigger $triggers `
    -Settings $settings -Force `
    -Description "Builds posts from inbox and schedules them on TikTok" | Out-Null

Write-Host "Task 'fablevibez auto-post' registered: runs at 09:00 and 21:00."
Write-Host "Log file: $here\logs\auto.log"
Write-Host "To remove it: Unregister-ScheduledTask -TaskName 'fablevibez auto-post' -Confirm:`$false"
