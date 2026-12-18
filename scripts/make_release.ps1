<#  Builds the release assets into release\ :
      HairStudio-v<ver>.zip               (end users: asi + one-click installer)
      HairStudio-DAZ-Converter-v<ver>.zip (developer preview converter source + docs)
      SHA256SUMS.txt
    Usage: powershell -File scripts\make_release.ps1 [-SkipBuild]
#>
param([switch]$SkipBuild)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$ver  = (Get-Content (Join-Path $root 'VERSION') -Raw).Trim()
if (-not $SkipBuild) { & cmd /c "`"$root\scripts\build.cmd`""; if ($LASTEXITCODE -ne 0) { throw 'build failed' } }
$asi = Join-Path $root 'dist\HairStudioAddon.asi'
if (-not (Test-Path $asi)) { throw 'dist\HairStudioAddon.asi missing - run scripts\build.cmd' }

$rel = Join-Path $root 'release'
if (Test-Path $rel) { Remove-Item $rel -Recurse -Force }
$stage = Join-Path $rel "HairStudio-v$ver"
New-Item -ItemType Directory -Force "$stage\HairStudioAddon", "$stage\docs" | Out-Null
Copy-Item "$root\installer\Install.cmd","$root\installer\Install.ps1","$root\installer\Uninstall.cmd" $stage
Copy-Item "$root\installer\HairStudioAddon\README.txt" "$stage\HairStudioAddon\"
Copy-Item $asi $stage
Copy-Item "$root\README.md","$root\LICENSE","$root\CHANGELOG.md" $stage
Copy-Item "$root\docs\NPC_HAIRSTYLES.md","$root\docs\TROUBLESHOOTING.md","$root\docs\CUSTOM_DAZ_HAIR.md" "$stage\docs\"
Compress-Archive -Path "$stage\*" -DestinationPath "$rel\HairStudio-v$ver.zip" -CompressionLevel Optimal

$cs = Join-Path $rel "HairStudio-DAZ-Converter-v$ver"
New-Item -ItemType Directory -Force "$cs\docs" | Out-Null
Get-ChildItem "$root\tools\daz_converter\*.py" | Copy-Item -Destination $cs
Copy-Item "$root\docs\DAZ_HAIR_PIPELINE.md","$root\docs\GTA_VI_STOCK_HAIR_INTERPRETATION_TABLE.md","$root\docs\CUSTOM_DAZ_HAIR.md" "$cs\docs\"
Copy-Item "$root\LICENSE" $cs
Set-Content "$cs\requirements.txt" "numpy`nscipy`npillow" -Encoding ASCII
Compress-Archive -Path "$cs\*" -DestinationPath "$rel\HairStudio-DAZ-Converter-v$ver.zip" -CompressionLevel Optimal

Get-ChildItem "$rel\*.zip" | ForEach-Object { "{0}  {1}" -f (Get-FileHash $_.FullName -Algorithm SHA256).Hash.ToLower(), $_.Name } | Set-Content "$rel\SHA256SUMS.txt" -Encoding ASCII
Get-ChildItem $rel -File | Select-Object Name, Length
