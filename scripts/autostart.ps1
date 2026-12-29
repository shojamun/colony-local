# Starts Colony whenever you sign in to Windows, without a window. No admin rights needed.
#   scripts\autostart.ps1            set it up (again, if the folder moved)
#   scripts\autostart.ps1 -Remove    take it away; Colony keeps running until `colony down`
param([switch]$Remove)
$ErrorActionPreference = 'Stop'
$name = 'Colony'
if ($Remove) { Unregister-ScheduledTask $name -Confirm:$false; "'$name' no longer starts at sign-in."; return }

$repo = Split-Path $PSScriptRoot
$uv = (Get-Command uv).Source
# everything Colony needs is in its own folder: `uv sync` there first, it makes .venv
$run = "`$env:COLONY_HOME = 'var'; " +
    "& '$uv' run --no-sync python -m colony up --remote *>> 'var\logs\up.out'"
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -WorkingDirectory $repo `
    -Argument "-NoProfile -NonInteractive -WindowStyle Hidden -Command `"$run`""
$me = "$env:USERDOMAIN\$env:USERNAME"
$when = New-ScheduledTaskTrigger -AtLogOn -User $me
$who = New-ScheduledTaskPrincipal -UserId $me -LogonType Interactive -RunLevel Limited
# a second start does nothing, and no time limit: the default would end Colony after three days
$how = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 5 -RestartInterval (New-TimeSpan -Minutes 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask $name -Action $action -Trigger $when -Principal $who -Settings $how -Force `
    -Description 'Keeps Colony running. Set up by scripts\autostart.ps1.' | Out-Null
"'$name' starts when $me signs in. Now: Start-ScheduledTask $name. Stop: uv run colony down"
