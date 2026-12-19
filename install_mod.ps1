param(
    [switch]$Build,
    [string]$GameManagedDir = ""
)

$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$modSrc = Join-Path $root 'mod\Shapez2AIBridge'
$dll = Join-Path $modSrc 'bin\Release\netstandard2.1\Shapez2AIBridge.dll'

if ($Build -or -not (Test-Path -LiteralPath $dll)) {
    if (-not $GameManagedDir) {
        $GameManagedDir = 'E:\shapez 2\shapez 2_Data\Managed'
    }
    if (-not (Test-Path -LiteralPath $GameManagedDir)) {
        throw "Game managed folder not found: $GameManagedDir (pass -GameManagedDir <path to shapez 2_Data\Managed>)"
    }
    Write-Host "building Shapez2AIBridge (Managed=$GameManagedDir) ..."
    & dotnet build $modSrc -c Release "-p:GameManagedDir=$GameManagedDir" -v minimal
    if ($LASTEXITCODE -ne 0) { throw "dotnet build failed ($LASTEXITCODE)" }
}

if (-not (Test-Path -LiteralPath $dll)) { throw "bridge dll not found after build: $dll" }

$persistent = Join-Path $env:USERPROFILE 'AppData\LocalLow\Tobspr Games\shapez 2'
$modsDir = Join-Path $persistent 'mods'
$target = Join-Path $modsDir 'Shapez2AIBridge'
New-Item -ItemType Directory -Force -Path $target | Out-Null

$game = Get-Process -Name 'shapez 2' -ErrorAction SilentlyContinue
if ($game) {
    throw "Shapez 2 is running (PID $($game.Id -join ',')). Close the game first, then re-run install_mod."
}

Copy-Item -LiteralPath $dll -Destination (Join-Path $target 'Shapez2AIBridge.dll') -Force
Copy-Item -LiteralPath (Join-Path $modSrc 'manifest.json') -Destination (Join-Path $target 'manifest.json') -Force

Write-Host "installed Shapez2AIBridge -> $target"
Write-Host "start Shapez 2, load a savegame, then check: curl.exe http://127.0.0.1:8765/api/health"
