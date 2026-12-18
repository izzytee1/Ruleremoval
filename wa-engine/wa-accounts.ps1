# Runs one WA engine per WhatsApp number on this PC.
#   add        start a new engine (next free port) and open its link page
#   start-all  start every engine set up on this PC that isn't running yet
#   open       open the link page of every running engine
#
# Engine 1 (the main one) keeps its data in ~\.wa-engine on port 8766.
# Engine N keeps its data in ~\.wa-engine-N on port 8765+N.
param([ValidateSet("add", "start-all", "open")][string]$Action = "start-all")

$ErrorActionPreference = "Stop"
$engineDir = $PSScriptRoot
$profilePath = Join-Path $engineDir '..\..\.instance\profile.json'
$isolated = Test-Path $profilePath
if ($isolated) {
    $profile = Get-Content $profilePath -Raw | ConvertFrom-Json
    if ($env:IPHONELINK_INSTANCE_ID -ne $profile.id -or -not $env:WA_ENGINE_DATA_DIR) {
        throw 'Use tools/instance.py run wa-accounts for this initialized installation.'
    }
    $accountRoot = Split-Path $env:WA_ENGINE_DATA_DIR -Parent
    $mainDir = $env:WA_ENGINE_DATA_DIR
    $mainPort = [int]$env:WA_ENGINE_PORT
    $prefix = 'wa-'
} else {
    $accountRoot = [Environment]::GetFolderPath('UserProfile')
    $mainDir = Join-Path $accountRoot '.wa-engine'
    $mainPort = 8766
    $prefix = '.wa-engine-'
}
$node = (Get-Command node -ErrorAction SilentlyContinue).Source
if (-not $node) { Write-Host "Node.js is not installed (https://nodejs.org)"; exit 1 }
if (-not (Test-Path (Join-Path $engineDir "node_modules"))) {
    Write-Host "Installing engine dependencies (first run only)..."
    Push-Location $engineDir; npm ci; Pop-Location
}

function Get-Engines {
    $engines = @([pscustomobject]@{ Dir = $mainDir; Port = $mainPort; N = 1 })
    Get-ChildItem $accountRoot -Directory -Filter "$prefix*" -ErrorAction SilentlyContinue | ForEach-Object {
        if ($_.Name -match ('^' + [regex]::Escape($prefix) + '(\d+)$')) {
            $n = [int]$Matches[1]
            $portFile = Join-Path $_.FullName "port.txt"
            $port = if (Test-Path $portFile) { [int](Get-Content $portFile) } elseif ($isolated) { throw 'Missing account port; inspect installation state.' } else { 8765 + $n }
            $engines += [pscustomobject]@{ Dir = $_.FullName; Port = $port; N = $n }
        }
    }
    $engines | Sort-Object N
}

function Test-Running($port) {
    [bool](Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue)
}

function Test-OwnEngine($port) {
    if (-not (Test-Running $port)) { return $false }
    if (-not $isolated) { return $true }
    try {
        $health = Invoke-RestMethod -Uri "http://127.0.0.1:$port/health" -TimeoutSec 2
        return $health.instance -eq $profile.id
    } catch { return $false }
}

function Start-Engine($engine) {
    if (Test-Running $engine.Port) {
        if ($isolated -and -not (Test-OwnEngine $engine.Port)) { throw "Port $($engine.Port) is occupied by another process." }
        Write-Host "WhatsApp $($engine.N) already running on :$($engine.Port)"; return
    }
    New-Item -ItemType Directory -Force $engine.Dir | Out-Null
    $env:WA_ENGINE_DATA_DIR = $engine.Dir
    $env:WA_ENGINE_PORT = "$($engine.Port)"
    $log = Join-Path $engine.Dir "engine.log"
    Start-Process -FilePath $node -ArgumentList "src\server.js" -WorkingDirectory $engineDir -WindowStyle Hidden `
        -RedirectStandardOutput $log -RedirectStandardError "$log.err" | Out-Null
    for ($i = 0; $i -lt 30 -and -not (Test-Running $engine.Port); $i++) { Start-Sleep -Milliseconds 500 }
    if (-not (Test-OwnEngine $engine.Port)) { throw "WhatsApp engine failed to start on :$($engine.Port)" }
    Write-Host "WhatsApp $($engine.N) started on :$($engine.Port)"
}

switch ($Action) {
    "start-all" { Get-Engines | Where-Object { Test-Path $_.Dir } | ForEach-Object { Start-Engine $_ } }
    "open" { Get-Engines | Where-Object { Test-OwnEngine $_.Port } | ForEach-Object { Start-Process "http://127.0.0.1:$($_.Port)/link" } }
    "add" {
        $existing = Get-Engines
        $main = $existing | Where-Object N -eq 1
        if (-not (Test-Path $main.Dir) -or -not (Test-Running $main.Port)) {
            $engine = $main
        } else {
            $n = 2
            while ($existing | Where-Object N -eq $n) { $n++ }
            $port = 8765 + $n
            if ($isolated) {
                do {
                    $listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 0)
                    $listener.Start()
                    $port = $listener.LocalEndpoint.Port
                    $listener.Stop()
                } while ($profile.ports.PSObject.Properties.Value -contains $port -or $existing.Port -contains $port)
            }
            $engine = [pscustomobject]@{ Dir = Join-Path $accountRoot "$prefix$n"; Port = $port; N = $n }
            New-Item -ItemType Directory -Force $engine.Dir | Out-Null
            Set-Content -Path (Join-Path $engine.Dir "port.txt") -Value $engine.Port -Encoding ascii
        }
        Start-Engine $engine
        Start-Process "http://127.0.0.1:$($engine.Port)/link"
    }
}
