<#
  Hair Studio installer.
  Copies HairStudioAddon.asi into your Vodka "mods" folder (the folder that contains ViceHook.dll)
  and creates the HairStudioAddon data folder next to it. Nothing in the game files is modified.

  Usage:  Install.cmd                 (auto-detects, asks only if it can't find the game)
          Install.cmd "D:\path\to\Vodka"   (or ...\Vodka\mods)
#>
param(
    [string]$Path = "",
    [switch]$Uninstall,
    [switch]$NoPause
)
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path

function Test-ModsDir([string]$d) {
    return ($d -and (Test-Path -LiteralPath (Join-Path $d 'ViceHook.dll')))
}

function Resolve-ModsDir([string]$p) {
    if (-not $p) { return $null }
    $p = $p.Trim('"').Trim()
    if (-not (Test-Path -LiteralPath $p)) { return $null }
    $cands = @($p, (Join-Path $p 'mods'), (Join-Path $p 'Vodka\mods'))
    foreach ($c in $cands) { if (Test-ModsDir $c) { return (Resolve-Path -LiteralPath $c).Path } }
    return $null
}

function Find-ModsDir {
    # 1) next to this script, or any parent folder (zip extracted inside the Vodka folder, etc.)
    $d = $here
    for ($i = 0; $i -lt 6 -and $d; $i++) {
        $r = Resolve-ModsDir $d
        if ($r) { return $r }
        $d = Split-Path -Parent $d
    }
    # 2) remembered location from an earlier install
    $mem = Join-Path $env:LOCALAPPDATA 'HairStudio\modsdir.txt'
    if (Test-Path -LiteralPath $mem) {
        $r = Resolve-ModsDir (Get-Content -LiteralPath $mem -Raw)
        if ($r) { return $r }
    }
    # 3) common locations (Downloads / Desktop / Documents / game drives), shallow search
    $roots = @("$env:USERPROFILE\Downloads", "$env:USERPROFILE\Desktop", "$env:USERPROFILE\Documents")
    foreach ($drv in (Get-PSDrive -PSProvider FileSystem)) {
        $roots += (Join-Path $drv.Root 'Downloads'); $roots += (Join-Path $drv.Root 'Games'); $roots += $drv.Root
    }
    foreach ($root in ($roots | Select-Object -Unique)) {
        if (-not (Test-Path -LiteralPath $root)) { continue }
        try {
            $hit = Get-ChildItem -LiteralPath $root -Directory -ErrorAction SilentlyContinue |
                ForEach-Object { Get-ChildItem -LiteralPath $_.FullName -Directory -ErrorAction SilentlyContinue } |
                Where-Object { $_.Name -eq 'Vodka' } | Select-Object -First 1
            if ($hit) { $r = Resolve-ModsDir $hit.FullName; if ($r) { return $r } }
            $direct = Join-Path $root 'Vodka'
            $r = Resolve-ModsDir $direct; if ($r) { return $r }
        } catch {}
    }
    return $null
}

function Pick-Folder {
    try {
        Add-Type -AssemblyName System.Windows.Forms
        $dlg = New-Object System.Windows.Forms.FolderBrowserDialog
        $dlg.Description = 'Select your Vodka folder (the one that contains ViceHook.dll, or its "mods" subfolder)'
        $dlg.ShowNewFolderButton = $false
        if ($dlg.ShowDialog() -eq 'OK') { return $dlg.SelectedPath }
    } catch {}
    return (Read-Host 'Paste the full path to your Vodka (or Vodka\mods) folder')
}

function Done([int]$code) {
    if (-not $NoPause) { Write-Host ''; Read-Host 'Press Enter to close' | Out-Null }
    exit $code
}

Write-Host '=== Hair Studio for GTA VI ===' -ForegroundColor Cyan

$mods = Resolve-ModsDir $Path
if (-not $mods) { Write-Host 'Looking for your Vodka mods folder...'; $mods = Find-ModsDir }
if (-not $mods) {
    Write-Host 'Could not find it automatically.' -ForegroundColor Yellow
    $mods = Resolve-ModsDir (Pick-Folder)
}
if (-not $mods) {
    Write-Host 'ERROR: that folder does not contain ViceHook.dll. Install the Vodka mod loader first.' -ForegroundColor Red
    Done 1
}
Write-Host "Mods folder: $mods"

$asiDst = Join-Path $mods 'HairStudioAddon.asi'
$dataDir = Join-Path $mods 'HairStudioAddon'

if ($Uninstall) {
    if (Test-Path -LiteralPath $asiDst) { Remove-Item -LiteralPath $asiDst -Force }
    Write-Host 'Removed HairStudioAddon.asi.' -ForegroundColor Green
    Write-Host "Your data folder was kept (custom DAZ hair + log): $dataDir"
    Write-Host 'Delete it manually if you no longer need it. No game files were ever modified.'
    Done 0
}

$asiSrc = Join-Path $here 'HairStudioAddon.asi'
if (-not (Test-Path -LiteralPath $asiSrc)) {
    Write-Host "ERROR: HairStudioAddon.asi is missing next to the installer ($asiSrc)." -ForegroundColor Red
    Done 1
}

try {
    if (Test-Path -LiteralPath $asiDst) {
        $bak = "$asiDst.previous"
        Copy-Item -LiteralPath $asiDst -Destination $bak -Force
        Write-Host 'Existing HairStudioAddon.asi backed up as HairStudioAddon.asi.previous'
    }
    Copy-Item -LiteralPath $asiSrc -Destination $asiDst -Force
} catch {
    Write-Host 'ERROR: could not write to the mods folder. Close GTA VI first (the file is in use) and run again.' -ForegroundColor Red
    Write-Host $_.Exception.Message
    Done 1
}

New-Item -ItemType Directory -Force -Path $dataDir | Out-Null
$stale = Join-Path $dataDir 'HairStudioAddon.log'
if (Test-Path -LiteralPath $stale) { Remove-Item -LiteralPath $stale -Force -ErrorAction SilentlyContinue }
$readme = Join-Path $here 'HairStudioAddon\README.txt'
if (Test-Path -LiteralPath $readme) { Copy-Item -LiteralPath $readme -Destination $dataDir -Force }

New-Item -ItemType Directory -Force -Path (Join-Path $env:LOCALAPPDATA 'HairStudio') | Out-Null
Set-Content -LiteralPath (Join-Path $env:LOCALAPPDATA 'HairStudio\modsdir.txt') -Value $mods -Encoding ASCII

Write-Host ''
Write-Host 'Installed!' -ForegroundColor Green
Write-Host '  1. Start GTA VI.'
Write-Host '  2. Barbershop -> Hairstyles -> the new "NPC" tab (next to Signature / Standard / Magazine / Special).'
Write-Host "  Log (if anything looks wrong): $dataDir\HairStudioAddon.log"
Done 0
