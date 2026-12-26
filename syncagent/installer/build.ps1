# Compile only. This script NEVER runs the installer, its EXE, or reg.exe.
# In a clean Windows CI runner:
#   pwsh -NoProfile -File syncagent/installer/build.ps1 `
#     -Version 0.3.1 -SourceExe C:\build\SwimTab-Sync.exe -OutputDir C:\artifacts

param(
    [string]$Version = (Get-Content -LiteralPath "$PSScriptRoot/../VERSION" -Raw).Trim(),
    [Parameter(Mandatory = $true)][string]$SourceExe,
    [Parameter(Mandatory = $true)][string]$OutputDir,
    [string]$CompilerPath
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

if ($Version -notmatch '^\d+\.\d+\.\d+$') {
    throw 'Version must be numeric major.minor.patch.'
}
if (-not (Test-Path -LiteralPath $SourceExe -PathType Leaf)) {
    throw 'Missing built SwimTab-Sync.exe. Build Go/Windows amd64 first.'
}

$SourceExe = (Resolve-Path -LiteralPath $SourceExe).Path
if ([System.IO.Path]::GetFileName($SourceExe) -ne 'SwimTab-Sync.exe') {
    throw 'SourceExe must point to the expected SwimTab-Sync.exe build.'
}

$metadata = [System.Diagnostics.FileVersionInfo]::GetVersionInfo($SourceExe)
if ($metadata.ProductName -ne 'SwimTab Sync' -or $metadata.ProductVersion -ne $Version -or $metadata.FileVersion -ne $Version) {
    throw "Expected a SwimTab Sync executable with Windows version resources for $Version."
}

if (-not $CompilerPath) {
    $iscc = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    if ($iscc) {
        $CompilerPath = $iscc.Source
    } else {
        foreach ($candidate in @(
            'C:\Program Files\Inno Setup 7\ISCC.exe',
            'C:\Program Files (x86)\Inno Setup 6\ISCC.exe',
            'C:\Program Files\Inno Setup 6\ISCC.exe'
        )) {
            if (Test-Path -LiteralPath $candidate -PathType Leaf) {
                $CompilerPath = $candidate
                break
            }
        }
    }
}
if (-not $CompilerPath -or -not (Test-Path -LiteralPath $CompilerPath -PathType Leaf)) {
    throw 'Inno Setup 6 or 7 ISCC.exe was not found. Compile in an isolated Windows CI runner.'
}

$OutputDir = [System.IO.Path]::GetFullPath($OutputDir)
New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null
$Script = Join-Path $PSScriptRoot 'SwimTab-Sync.iss'

& $CompilerPath "/DAppVersion=$Version" "/DSourceExe=$SourceExe" "/DOutputDir=$OutputDir" $Script
if ($LASTEXITCODE -ne 0) {
    throw "Inno Setup compilation failed with exit code $LASTEXITCODE."
}

$Artifact = Join-Path $OutputDir "SwimTab-Sync-Setup-$Version.exe"
if (-not (Test-Path -LiteralPath $Artifact -PathType Leaf)) {
    throw 'Inno Setup completed but did not produce the versioned installer filename.'
}
# Installed clients look up this exact asset in each GitHub release.
Copy-Item -LiteralPath $Artifact -Destination (Join-Path $OutputDir 'SwimTab-Sync-Setup.exe') -Force
Write-Output $Artifact
