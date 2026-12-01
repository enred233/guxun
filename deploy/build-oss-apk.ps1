$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$DistDir = Join-Path $RepoRoot "dist"

Push-Location (Join-Path $RepoRoot "android")
try {
    .\gradlew.bat clean :app:assembleRelease '-PserverUrl=' '-PserverCandidates=' '-PapiToken=' '-PdiscoveryUrl='
    if ($LASTEXITCODE -ne 0) {
        throw "Gradle failed with exit code $LASTEXITCODE."
    }
    New-Item -ItemType Directory -Path $DistDir -Force | Out-Null
    Copy-Item -LiteralPath "app/build/outputs/apk/release/app-release.apk" -Destination (Join-Path $DistDir "guxun-oss.apk")
    Write-Output "APK written to dist/guxun-oss.apk"
} finally {
    Pop-Location
}
