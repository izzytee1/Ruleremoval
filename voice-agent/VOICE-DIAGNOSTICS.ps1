param([string]$Origin = "http://127.0.0.1:3000")
$ErrorActionPreference = "Stop"
try {
  $status = Invoke-RestMethod -Uri "http://127.0.0.1:8796/status" -Method Get -TimeoutSec 5
  if (-not $status.ok) { throw "Helper returned ok=false" }
  Write-Host "PASS helper status: state=$($status.state), stt=$($status.stt), relay=$($status.relay)" -ForegroundColor Green
} catch {
  Write-Host "FAIL helper status: $($_.Exception.Message)" -ForegroundColor Red
  Write-Host "Start START-VOICE-AGENT.cmd and check Windows microphone privacy settings." -ForegroundColor Yellow
  exit 1
}
try {
  $response = Invoke-WebRequest -Uri "http://127.0.0.1:8796/status" -Method Options -Headers @{ Origin = $Origin; 'Access-Control-Request-Method' = 'POST' } -TimeoutSec 5
  if ($response.Headers['Access-Control-Allow-Origin'] -ne $Origin) { throw "Origin was not allowed: $Origin" }
  Write-Host "PASS CORS origin: $Origin" -ForegroundColor Green
} catch { Write-Host "FAIL CORS origin: $($_.Exception.Message)" -ForegroundColor Red; exit 1 }
exit 0
