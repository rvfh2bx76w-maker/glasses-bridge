# Glasses Bridge installer for EVO-X1. Safe to run again any time.
#
#   & "C:\Users\Michael Bever\Tools\glasses-bridge\server\install.ps1" -Ref v0.4.0
#
# What it does:
#   1. Optionally moves the repo to a tag or branch (-Ref). server\config.json is never touched.
#   2. Registers ONE scheduled task, "GlassesBridge", running bridge.py on 127.0.0.1:8796:
#      starts at boot (if allowed) and at logon, re-checks every 2 minutes (a second copy
#      never starts), and restarts after a crash.
#   3. Removes the old GlassesBridge_Receiver and GlassesBridge_Conductor tasks (port 8797 retires).
#   4. Restarts the service and prints /health.
# It does not change Tailscale. Port 8796 is already published on the tailnet.
param([string]$Ref = "", [switch]$NoRestart)
$ErrorActionPreference = "Stop"
$server = Split-Path -Parent $MyInvocation.MyCommand.Path
$repo = Split-Path -Parent $server
$name = "GlassesBridge"
# The real account (USERDOMAIN can read WORKGROUP in remote shells).
$me = [Security.Principal.WindowsIdentity]::GetCurrent().Name

function Say($m) { Write-Output "[install] $m" }

# 1. code
if ($Ref) {
    $git = "C:\Program Files\Git\cmd\git.exe"
    if (-not (Test-Path $git)) { $git = (Get-Command git).Source }
    $dirty = & $git -C $repo status --porcelain --untracked-files=no
    if ($dirty) { throw "Local changes in the repo; not switching code: $dirty" }
    & $git -C $repo fetch --tags --quiet origin
    & $git -C $repo checkout --quiet --detach $Ref
    if ($LASTEXITCODE) { throw "git checkout $Ref failed" }
    Say "code at $Ref ($(& $git -C $repo rev-parse --short HEAD))"
    # PowerShell already loaded the old copy of this file; run the new one.
    & (Join-Path $server "install.ps1") -NoRestart:$NoRestart
    exit $LASTEXITCODE
}
$cfg = Join-Path $server "config.json"
if (-not (Test-Path $cfg)) {
    Copy-Item (Join-Path $server "config.example.json") $cfg
    Say "made config.json from the example; set allowed_logins in it"
}
$port = (Get-Content $cfg -Raw | ConvertFrom-Json).port
if (-not $port) { $port = 8796 }

# 2. python
$py = $null
foreach ($p in @("$env:LOCALAPPDATA\Programs\Python\Python312\pythonw.exe",
                 (Get-Command pythonw -ErrorAction SilentlyContinue).Source)) {
    if ($p -and (Test-Path $p)) { $py = $p; break }
}
if (-not $py) { throw "pythonw.exe not found" }
& ($py -replace 'pythonw\.exe$', 'python.exe') -c "import numpy, PIL" 2>$null
if ($LASTEXITCODE) { Say "warning: numpy or Pillow missing; Read screen will fail" }

# 3. task
$action = New-ScheduledTaskAction -Execute $py -Argument "`"$server\bridge.py`"" -WorkingDirectory $server
$watch = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 2)
$logon = New-ScheduledTaskTrigger -AtLogOn -User $me
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
$mode = ""
try {
    # Best: runs at boot, before anyone logs on (needs an elevated shell).
    $boot = New-ScheduledTaskTrigger -AtStartup
    $who = New-ScheduledTaskPrincipal -UserId $me -LogonType S4U -RunLevel Limited
    Register-ScheduledTask -TaskName $name -Action $action -Trigger @($boot, $logon, $watch) `
        -Principal $who -Settings $settings -Force -ErrorAction Stop | Out-Null
    $mode = "starts at boot, no logon needed"
} catch {
    $who = New-ScheduledTaskPrincipal -UserId $me -LogonType Interactive -RunLevel Limited
    Register-ScheduledTask -TaskName $name -Action $action -Trigger @($logon, $watch) `
        -Principal $who -Settings $settings -Force -ErrorAction Stop | Out-Null
    $mode = "starts at logon (run this once from an admin PowerShell to start at boot)"
}
if (-not (Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue)) { throw "task $name was not created" }
Say "task $name registered: $mode"

# 4. retire the old two-service setup
foreach ($old in "GlassesBridge_Receiver", "GlassesBridge_Conductor") {
    if (Get-ScheduledTask -TaskName $old -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskName $old -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $old -Confirm:$false
        Say "removed old task $old"
    }
}
Start-Sleep -Seconds 2

# 5. (re)start and check
if (-not $NoRestart) {
    Stop-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 1
}
Start-ScheduledTask -TaskName $name
$ok = $false
for ($i = 0; $i -lt 20; $i++) {
    Start-Sleep -Seconds 1
    try {
        $h = Invoke-RestMethod -Uri "http://127.0.0.1:$port/health" -TimeoutSec 3
        if ($h.ok) { $ok = $true; break }
    } catch {}
}
if ($ok) { Say "healthy: version $($h.version) on 127.0.0.1:$port" }
else {
    Say "NOT healthy; last log lines:"
    Get-Content (Join-Path $repo "data\bridge.log") -Tail 20 -ErrorAction SilentlyContinue
    exit 1
}
$tail = Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue | Where-Object { $_.LocalAddress -like "100.*" }
if ($tail) { Say "tailnet: port $port is published" } else { Say "tailnet: port $port is NOT published yet" }
