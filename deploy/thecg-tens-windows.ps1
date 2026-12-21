# The 02:00 schedule on Windows: the same entry point the Linux timer runs.
#
#   powershell.exe -NoProfile -ExecutionPolicy Bypass -File deploy\thecg-tens-windows.ps1
#
# It registers one task for the signed-in user, called "TheCG daily tens". The task
# runs tools\daily_tens.py with this machine's Python and appends its output to
# logs\daily.log, so a run that fails still leaves its reason behind.
$ErrorActionPreference = "Stop"

$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$logs = Join-Path $root "logs"
New-Item -ItemType Directory -Force -Path $logs | Out-Null

$python = Join-Path $env:LOCALAPPDATA "Programs\Python\Python313\pythonw.exe"
if (-not (Test-Path $python)) {
    $python = Join-Path $env:LOCALAPPDATA "Programs\Python\Python313\python.exe"
}
if (-not (Test-Path $python)) {
    $found = Get-Command python -ErrorAction SilentlyContinue
    if ($found -and $found.Source -notlike "*WindowsApps*") { $python = $found.Source }
}
if (-not (Test-Path $python)) { throw "No Python found. Install Python 3 first." }

# pythonw has no console: a console opened by a task can be closed by the system,
# and the run then ends with 0xC000013A before it writes anything. The output is
# written to logs\daily.log by tools\daily_task.py itself.
$action = New-ScheduledTaskAction -Execute $python `
    -Argument "tools\daily_task.py" `
    -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -Daily -At 02:00
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 1)

Register-ScheduledTask -TaskName "TheCG daily tens" -Action $action -Trigger $trigger `
    -Settings $settings -Description "Grade the daily ten at 02:00 with tools/daily_tens.py" -Force | Out-Null

$task = Get-ScheduledTask -TaskName "TheCG daily tens"
[pscustomobject]@{
    Task     = $task.TaskName
    State    = $task.State
    Next     = ($task.Triggers | Select-Object -First 1).StartBoundary
    Command  = $action.Execute
    Argument = $action.Arguments
} | Format-List
