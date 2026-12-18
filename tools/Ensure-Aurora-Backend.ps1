$ErrorActionPreference = 'Stop'

if (Get-NetTCPConnection -LocalPort 18781 -State Listen -ErrorAction SilentlyContinue) {
    exit 0
}

$launcher = Join-Path $PSScriptRoot 'Start-Aurora-Backend-Safe.ps1'
$status = 'C:\Users\kylem\AppData\Local\iPhoneLink\TeamChat06\aurora-recovery-status.log'
Add-Content -LiteralPath $status -Value "$(Get-Date -Format o) Aurora port 18781 absent; starting approved backend"
& $launcher
exit $LASTEXITCODE
