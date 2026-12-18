param([string]$Origin = "http://127.0.0.1:3000", [string]$ApiBase = "http://127.0.0.1:3000/api/v1", [string]$ClientId = "windows-test-$([guid]::NewGuid().ToString('N'))", [string]$Token = $env:FORGE_TEST_CRM_TOKEN)
$ErrorActionPreference = "Stop"
$helper = "http://127.0.0.1:8796"; $headers = @{ Origin = $Origin }; $pass = 0; $fail = 0
function Check([string]$Name, [scriptblock]$Action) { try { & $Action; Write-Host "PASS $Name" -ForegroundColor Green; $script:pass++ } catch { Write-Host "FAIL $Name :: $($_.Exception.Message)" -ForegroundColor Red; $script:fail++ } }
Check "helper status" { $s = Invoke-RestMethod "$helper/status" -Headers $headers -TimeoutSec 5; if (-not $s.ok) { throw "ok=false" } }
$jsonHeaders = $headers + @{ 'Content-Type' = 'application/json' }
Check "session registration" { $b = @{ api_base=$ApiBase; token=$Token; client_id=$ClientId } | ConvertTo-Json; $r = Invoke-RestMethod "$helper/session" -Method Post -Headers $jsonHeaders -Body $b -TimeoutSec 5; if (-not $r.ok) { throw "session rejected" } }
Check "manual listen" { $b = @{ purpose='command'; manual=$true; client_id=$ClientId } | ConvertTo-Json; Invoke-RestMethod "$helper/listen" -Method Post -Headers $jsonHeaders -Body $b -TimeoutSec 5 | Out-Null }
Check "cancel releases recording" { $b = @{ client_id=$ClientId } | ConvertTo-Json; $r = Invoke-RestMethod "$helper/cancel" -Method Post -Headers $jsonHeaders -Body $b -TimeoutSec 5; if (-not $r.ok) { throw "cancel rejected" } }
Check "stale client rejected" { $b = @{ purpose='command'; manual=$true; client_id="$ClientId-stale" } | ConvertTo-Json; try { Invoke-RestMethod "$helper/listen" -Method Post -Headers $jsonHeaders -Body $b -TimeoutSec 5 | Out-Null; throw "stale client accepted" } catch { if ($_.Exception.Response.StatusCode.value__ -ne 409) { throw } } }
Write-Host "`nSafe helper checks: $pass passed, $fail failed." -ForegroundColor Cyan
Write-Host "These checks do not place calls, send messages, or verify speech recognition." -ForegroundColor Yellow
if ($fail -gt 0) { exit 1 } else { exit 0 }
