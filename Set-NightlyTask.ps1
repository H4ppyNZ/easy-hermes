# Registers a daily scheduled task that runs the NightlyRestartTask (hermes update,
# model selector, gateway restart, extra tasks). Runs as the same user that
# owns the Hermes gateway (Interactive), NOT as SYSTEM, because Hermes lives in
# that user's profile.
#
# Usage:
#   .\Set-NightlyTask.ps1
#   .\Set-NightlyTask.ps1 -RunAt '3:00AM'
#   .\Set-NightlyTask.ps1 -HermesHome 'C:\Users\OtherUser\AppData\Local\hermes'
#
# Extra tasks for the nightly run are NOT registered here. NightlyRestartTask.ps1
# reads a gitignored extra-tasks.ps1 next to itself on every run, so editing that
# file needs no re-registration. See docs/nightly-restart.md.

param(
    [string]$HermesUser = $env:USERNAME,
    [string]$RunAt = '3:00AM',
    [string]$HermesHome = ''
)

$ErrorActionPreference = 'Stop'

# Same auto-sense precedence as NightlyRestartTask.ps1 and hermes-setup.ps1:
# explicit -HermesHome wins, then HERMES_HOME, then this user's LOCALAPPDATA.
if (-not $HermesHome) {
    $HermesHome = if ($env:HERMES_HOME) { $env:HERMES_HOME } else { Join-Path $env:LOCALAPPDATA 'hermes' }
}

$taskName = 'Nightly Restart'
$taskScript = Join-Path $PSScriptRoot 'NightlyRestartTask.ps1'

if (-not (Test-Path -LiteralPath $taskScript -PathType Leaf)) {
    throw "Task script not found: $taskScript"
}

# The nightly job's HermesHome is forwarded explicitly so the task action
# matches what the registrar resolved. Both ends auto-sense the same way
# (-HermesHome > HERMES_HOME > LOCALAPPDATA), so an HERMES_HOME override
# survives until the task fires.
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$taskScript`" -HermesHome `"$HermesHome`""
$trigger = New-ScheduledTaskTrigger -Daily -At $RunAt
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 2) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId $HermesUser -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $taskName -TaskPath '\Hermes\' -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Force | Out-Null

Write-Output "Scheduled task '$taskName' will run '$taskScript' -HermesHome '$HermesHome' daily at $RunAt as '$HermesUser'."
Write-Output "NOTE: an Interactive-principal task only fires when '$HermesUser' is logged on."
Write-Output "      For unattended runs use -LogonType S4U with a stored credential."
