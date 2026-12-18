$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot

# Build output is generated, not checked in; audit the sources only. This script
# is excluded because it necessarily contains the very patterns it searches for.
$sources = Get-ChildItem $root -Recurse -File |
    Where-Object { $_.FullName -notmatch '\\(bin|obj|dist)\\' -and $_.FullName -ne $PSCommandPath }

$visual = $sources | Where-Object { $_.Extension -match '^\.(html|css|png|jpg|jpeg|gif|svg|ico|webp|xaml)$' }
if ($visual) { throw "Front-end or image files remain: $($visual.Name -join ', ')" }

$code = $sources | Where-Object { $_.Extension -eq '.cs' }

$uiRefs = $code | Select-String -Pattern 'System.Windows.Forms|System.Windows.Controls|MessageBox|MainForm|ApplicationConfiguration'
if ($uiRefs) { throw 'Front-end UI code remains.' }

$scannerRefs = $sources | Select-String -Pattern 'scanner' -SimpleMatch
if ($scannerRefs) { throw 'Scanner remnants remain; the scanner ships as a separate module.' }

$brandRefs = $sources | Select-String -Pattern 'qik ?reach'
if ($brandRefs) { throw 'Retired product branding remains.' }

Write-Host "Source audit passed. $($code.Count) C# file(s) checked."
