# Turns the glasses connector for AI apps on or off. Run it yourself on EVO-X1.
#
#   & "$env:USERPROFILE\Tools\glasses-bridge\server\connector.ps1"        turn on
#   & "$env:USERPROFILE\Tools\glasses-bridge\server\connector.ps1" -Off   turn off
#
# On: makes a secret key, restarts the bridge, and publishes ONLY 127.0.0.1:8799 to the
# internet with Tailscale Funnel. The key goes to the clipboard, never to the screen.
param([switch]$Off, [int]$Port = 10000)
$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot
$keyFile = Join-Path $repo "data\mcp_token"
function Say($m) { Write-Output "[connector] $m" }
function RestartBridge {
    Stop-ScheduledTask -TaskName GlassesBridge -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 2
    Start-ScheduledTask -TaskName GlassesBridge
}
$ts = (Get-Command tailscale -ErrorAction SilentlyContinue).Source
if (-not $ts) { $ts = "C:\Program Files\Tailscale\tailscale.exe" }

if ($Off) {
    & $ts funnel --https=$Port off
    if (Test-Path $keyFile) { Remove-Item $keyFile }
    RestartBridge
    Say "off; the key is deleted"
    exit 0
}

# Never turn a private tailnet page on that port into a public one.
$serve = (& $ts serve status --json | Out-String) | ConvertFrom-Json
if ($serve.TCP -and $serve.TCP."$Port" -and -not (Test-Path $keyFile)) {
    throw "Port $Port already serves something on this PC. Pick another Funnel port (443, 8443, or 10000)."
}
if (-not (Test-Path $keyFile)) {
    $bytes = New-Object byte[] 32
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    New-Item -ItemType Directory -Force (Split-Path $keyFile) | Out-Null
    Set-Content -Path $keyFile -Value (($bytes | ForEach-Object { $_.ToString("x2") }) -join "") -Encoding ascii
}
RestartBridge
Start-Sleep -Seconds 4
& $ts funnel --bg --https=$Port http://127.0.0.1:8799
if ($LASTEXITCODE) { throw "Funnel did not start. If Tailscale showed a link above, open it, allow Funnel, and run this again." }
$name = ((& $ts status --json | Out-String) | ConvertFrom-Json).Self.DNSName.TrimEnd(".")
Set-Clipboard ("Bearer " + (Get-Content $keyFile -Raw).Trim())
Say "on. In claude.ai add a custom connector:"
Say "  URL:    https://${name}:$Port/mcp"
Say "  Under Request headers: Authorization, then paste (it is on your clipboard)."
Say "  If the form adds the word Bearer by itself, delete the one you pasted."
