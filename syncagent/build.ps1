# Build only. Never start Sync or the installer.
$ErrorActionPreference = 'Stop'
Push-Location $PSScriptRoot
$previousCGO = $env:CGO_ENABLED
$previousOS = $env:GOOS
$previousArch = $env:GOARCH
try {
    $version = (Get-Content -LiteralPath VERSION -Raw).Trim()
    if ($version -notmatch '^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$') {
        throw 'Invalid release version in syncagent/VERSION.'
    }
    & go run github.com/tc-hib/go-winres@v0.3.3 make --arch amd64 --file-version $version --product-version $version
    if ($LASTEXITCODE) { throw 'Failed to generate Windows resources.' }
    $env:CGO_ENABLED = '0'
    $env:GOOS = 'windows'
    $env:GOARCH = 'amd64'
    & go build -trimpath -ldflags '-s -w -H windowsgui' -o SwimTab-Sync.exe .
    if ($LASTEXITCODE) { throw 'Failed to build SwimTab Sync.' }
    & ./installer/build.ps1 -Version $version -SourceExe "$PSScriptRoot/SwimTab-Sync.exe" -OutputDir "$PSScriptRoot/installer/output"
} finally {
    $env:CGO_ENABLED = $previousCGO
    $env:GOOS = $previousOS
    $env:GOARCH = $previousArch
    Pop-Location
}
