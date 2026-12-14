# Installs the glasses conductor on EVO-X1 as a logon scheduled task on 127.0.0.1:8797.
# Run from the server folder copy at C:\Users\<you>\Tools\glasses-bridge\server.
# Publishing it on the tailnet (https 8797, tailnet only, never funnel) is a separate
# one-time step; see docs/CONTROLS.md.
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$py = (Get-Command pythonw -ErrorAction SilentlyContinue).Source
if (-not $py) { $py = (Get-Command python).Source }
$action = New-ScheduledTaskAction -Execute $py -Argument "`"$dir\conductor.py`"" -WorkingDirectory $dir
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName "GlassesBridge_Conductor" -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Stop-ScheduledTask -TaskName "GlassesBridge_Conductor" -ErrorAction SilentlyContinue
Start-ScheduledTask -TaskName "GlassesBridge_Conductor"
Start-Sleep -Seconds 3
try { (Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8797/health -TimeoutSec 5).Content } catch { "health check failed: $($_.Exception.Message)" }
