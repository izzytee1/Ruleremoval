$ErrorActionPreference = 'Stop'

$checkout = 'C:\Users\kylem\StudioPhone36-Codex\Backend-Integration\backend\backend'
$instance = 'C:\Users\kylem\AppData\Local\iPhoneLink\R14\.instance'
$data = 'C:\Users\kylem\AppData\Local\iPhoneLink\TeamChat06'
$python = 'C:\Users\kylem\StudioPhone36-Codex\Backend-Test-Venv\Scripts\python.exe'

if (Get-NetTCPConnection -LocalPort 18781 -State Listen -ErrorAction SilentlyContinue) {
    throw 'Aurora API port 18781 is already in use.'
}
if (-not (Test-Path -LiteralPath $python)) { throw 'Aurora Python is missing.' }
if (-not (Test-Path -LiteralPath (Join-Path $data 'postgres-copy\PG_VERSION'))) {
    throw 'The copied database is missing.'
}
if (-not (Get-NetTCPConnection -LocalPort 55436 -State Listen -ErrorAction SilentlyContinue)) {
    throw 'The copied database is not listening on port 55436.'
}

$profile = Get-Content -LiteralPath (Join-Path $instance 'profile.json') -Raw | ConvertFrom-Json
$runtime = Get-Content -LiteralPath (Join-Path $instance 'runtime.json') -Raw | ConvertFrom-Json
$uri = [Uri]$runtime.database_url
if ($uri.Host -ne '127.0.0.1' -or
    $uri.AbsolutePath.TrimStart('/') -ne $profile.database -or
    $uri.UserInfo.Split(':')[0] -ne ('crm_' + $profile.id) -or
    $profile.id -notmatch '^[a-f0-9]{24}$') {
    throw 'Aurora database identity does not match the installed profile.'
}
$database = [UriBuilder]::new($uri)
$database.Port = 55436

$env:FORGE_CONFIG_FILE = ''
$env:FORGE_INSTANCE_ID = $profile.id
$env:FORGE_DATABASE_URL = $database.Uri.AbsoluteUri
$env:FORGE_SECRET_KEY = (Get-Content -LiteralPath (Join-Path $data 'preview-secret.txt') -Raw).Trim()
$env:FORGE_ENV = 'development'
$env:FORGE_AUTH_BACKEND = 'crm'
# Require real sign-in in this local CRM.
$env:FORGE_SESSION_COOKIE_SECURE = 'false'
$env:FORGE_STORAGE_BACKEND = 'local'
$env:FORGE_STORAGE_LOCAL_ROOT = Join-Path $data 'documents'
$env:FORGE_BACKGROUND_TASKS_ENABLED = 'false'
$env:FORGE_AURORA_EMAIL_AUTOSYNC_ENABLED = 'true'
$env:AURORA_PHONE_DISCOVERY = '0'
$env:FORGE_ALLOWED_ORIGINS = 'http://127.0.0.1:18782'
$env:PYTHONPATH = Join-Path $checkout 'src'

Set-Location -LiteralPath $checkout
$log = Join-Path $data 'aurora-api.log'
$redactions = @($env:FORGE_SECRET_KEY, $runtime.database_url,
    $database.Uri.AbsoluteUri, $uri.UserInfo,
    [Uri]::UnescapeDataString($uri.UserInfo.Split(':', 2)[1]))
Add-Content -LiteralPath $log -Value "$(Get-Date -Format o) Aurora backend starting; background jobs off"
$ErrorActionPreference = 'Continue'
& $python -m uvicorn forge_backend.main:app --host 127.0.0.1 --port 18781 --no-access-log 2>&1 |
    ForEach-Object {
        $line = $_.ToString()
        foreach ($secret in $redactions) {
            if ($secret) { $line = $line.Replace($secret, '[REDACTED]') }
        }
        $line = $line -replace '(?i)(password|secret|token)\s*[:=]\s*\S+', '$1=[REDACTED]'
        Add-Content -LiteralPath $log -Value $line
    }
$result = $LASTEXITCODE
Add-Content -LiteralPath $log -Value "$(Get-Date -Format o) Aurora backend exited with code $result"
exit $result
