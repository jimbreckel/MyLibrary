param(
    [string]$Notes = "v1.0.0: Standalone MyLibrary Music jukebox app — instant bookmark-free MP3 & .zip album streaming, Shuffle/Repeat queue, MediaSession lock-screen/Bluetooth car controls, offline track/album downloads, 1-tap Move to Audiobooks triage, and OTA self-updater.",
    [string]$WebDavPublishDir = ""
)

$ErrorActionPreference = "Stop"
$androidRoot = Join-Path $env:LOCALAPPDATA "Android"
$sdkDir = if ($env:ANDROID_HOME -and (Test-Path $env:ANDROID_HOME)) {
    $env:ANDROID_HOME
} else {
    Join-Path $androidRoot "Sdk"
}

$jdkDir = $null
if (Test-Path (Join-Path $androidRoot "jdk17")) {
    $jdkDir = (Get-ChildItem (Join-Path $androidRoot "jdk17") -Directory -ErrorAction SilentlyContinue | Select-Object -First 1).FullName
}
if (-not $jdkDir -and (Test-Path "C:\Program Files\Eclipse Adoptium")) {
    $cand = Get-ChildItem "C:\Program Files\Eclipse Adoptium" -Directory -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -match '^jdk-(17|21)' } |
        Sort-Object Name |
        Select-Object -First 1
    if ($cand) { $jdkDir = $cand.FullName }
}
if (-not $jdkDir -and $env:JAVA_HOME -and (Test-Path $env:JAVA_HOME)) {
    $jdkDir = $env:JAVA_HOME
}
if (-not $jdkDir) {
    throw "Could not find JDK 17 or JDK 21."
}

$localGradle = Join-Path $androidRoot "gradle\gradle-8.11.1\bin\gradle.bat"
$gradleCmd = if (Test-Path $localGradle) { $localGradle } else { Join-Path $PSScriptRoot "gradlew.bat" }

$escapedSdk = ($sdkDir -replace '\\', '\\') -replace ':', '\:'
[System.IO.File]::WriteAllText((Join-Path $PSScriptRoot "local.properties"), "sdk.dir=$escapedSdk`n", [System.Text.UTF8Encoding]::new($false))

if (-not $WebDavPublishDir) {
    foreach ($candParent in @("U:\webdav\Apps", "\\192.168.1.43\common\webdav\Apps", "\\NAS\common\webdav\Apps")) {
        if (Test-Path $candParent) {
            $WebDavPublishDir = Join-Path $candParent "Music"
            if (-not (Test-Path $WebDavPublishDir)) {
                New-Item -ItemType Directory -Force -Path $WebDavPublishDir | Out-Null
            }
            break
        }
    }
}

$env:JAVA_HOME = $jdkDir
$env:ANDROID_HOME = $sdkDir
$env:ANDROID_SDK_ROOT = $sdkDir
$env:PATH = "$jdkDir\bin;$sdkDir\platform-tools;$env:PATH"

Write-Host "Using JAVA_HOME=$jdkDir" -ForegroundColor DarkGray
Write-Host "Using ANDROID_HOME=$sdkDir" -ForegroundColor DarkGray

Push-Location $PSScriptRoot
try {
    $dexArc = Join-Path $PSScriptRoot "app\build\intermediates\project_dex_archive"
    if (Test-Path $dexArc) { Remove-Item -Recurse -Force $dexArc }
    & $gradleCmd assembleDebug --no-daemon
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    $apk = Join-Path $PSScriptRoot "app\build\outputs\apk\debug\app-debug.apk"
    if (Test-Path $apk) {
        $sizeBytes = (Get-Item $apk).Length
        $sizeMb = [Math]::Round($sizeBytes / 1MB, 2)
        Write-Host "`nBUILD SUCCESSFUL: $apk ($sizeMb MB)" -ForegroundColor Green

        $gradleText = Get-Content (Join-Path $PSScriptRoot "app\build.gradle.kts") -Raw
        $vCode = if ($gradleText -match 'versionCode\s*=\s*(\d+)') { [int]$Matches[1] } else { 1 }
        $vName = if ($gradleText -match 'versionName\s*=\s*"([^"]+)"') { $Matches[1] } else { "1.0.0" }

        if ($WebDavPublishDir -and (Test-Path $WebDavPublishDir)) {
            $destApk = Join-Path $WebDavPublishDir "MyLibraryMusic.apk"
            $destVer = Join-Path $WebDavPublishDir "version.json"
            Copy-Item $apk $destApk -Force
            $verObj = [ordered]@{
                versionCode = $vCode
                versionName = $vName
                apkFile     = "MyLibraryMusic.apk"
                sizeBytes   = $sizeBytes
                builtAt     = (Get-Date).ToString("yyyy-MM-dd HH:mm:ss")
                notes       = $Notes
            }
            $jsonStr = $verObj | ConvertTo-Json -Depth 4
            [System.IO.File]::WriteAllText($destVer, $jsonStr, [System.Text.UTF8Encoding]::new($false))
            Write-Host "PUBLISHED OTA UPDATE: v$vName (build $vCode) -> $destApk + version.json" -ForegroundColor Cyan
        }
    }
} finally {
    Pop-Location
}
