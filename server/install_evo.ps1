# Installs the receiver on EVO-X1: a logon scheduled task plus a tailnet-only
# `tailscale serve` on https port 8796. Run from the repo's server folder copy at
# C:\Users\<you>\Tools\glasses-bridge\server. Needs config.json (see config.example.json).
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$py = (Get-Command pythonw -ErrorAction SilentlyContinue).Source
if (-not $py) { $py = (Get-Command python).Source }
$action = New-ScheduledTaskAction -Execute $py -Argument "`"$dir\receiver.py`"" -WorkingDirectory $dir
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName "GlassesBridge_Receiver" -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName "GlassesBridge_Receiver"
& "C:\Program Files\Tailscale\tailscale.exe" serve --bg --https=8796 http://127.0.0.1:8796
