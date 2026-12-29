param(
    [string]$Notes = "v1.9.7: Per-chapter offline download badge (X/Y Offline + Update), Wi-Fi auto-update/auto-download for Read-to-Me, finished download auto-prune, and Moon+ Wi-Fi auto-sync mode (default Notify).",
    [string]$WebDavPublishDir = ""
)

$ErrorActionPreference = "Stop"
$androidRoot = Join-Path $env:LOCALAPPDATA "Android"
$sdkDir = if ($env:ANDROID_HOME -and (Test-Path $env:ANDROID_HOME)) {
    $env:ANDROID_HOME
} else {
    Join-Path $androidRoot "Sdk"
}

# Auto-detect JDK 17/21 across both laptops (%LOCALAPPDATA%\Android\jdk17 or Eclipse Adoptium)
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
    throw "Could not find JDK 17 or JDK 21. Please install Eclipse Adoptium JDK 17."
}

# Auto-detect Gradle 8.11.1 or use ./gradlew.bat
$localGradle = Join-Path $androidRoot "gradle\gradle-8.11.1\bin\gradle.bat"
$gradleCmd = if (Test-Path $localGradle) { $localGradle } else { Join-Path $PSScriptRoot "gradlew.bat" }

# Keep local.properties in sync with the active machine's SDK path
$escapedSdk = ($sdkDir -replace '\\', '\\') -replace ':', '\:'
[System.IO.File]::WriteAllText((Join-Path $PSScriptRoot "local.properties"), "sdk.dir=$escapedSdk`n", [System.Text.UTF8Encoding]::new($false))

# Auto-detect WebDAV publish folder (mapped U:\ drive or NAS UNC path)
if (-not $WebDavPublishDir) {
    foreach ($candDir in @("U:\webdav\Apps\Audiobooks", "\\192.168.1.43\common\webdav\Apps\Audiobooks", "\\NAS\common\webdav\Apps\Audiobooks")) {
        if (Test-Path $candDir) {
            $WebDavPublishDir = $candDir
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

        # Parse versionCode & versionName from app/build.gradle.kts
        $gradleText = Get-Content (Join-Path $PSScriptRoot "app\build.gradle.kts") -Raw
        $vCode = if ($gradleText -match 'versionCode\s*=\s*(\d+)') { [int]$Matches[1] } else { 1 }
        $vName = if ($gradleText -match 'versionName\s*=\s*"([^"]+)"') { $Matches[1] } else { "1.0.0" }

        if ($WebDavPublishDir -and (Test-Path $WebDavPublishDir)) {
            $destApk = Join-Path $WebDavPublishDir "MyLibraryAudio.apk"
            $destVer = Join-Path $WebDavPublishDir "version.json"
            Copy-Item $apk $destApk -Force
            $verObj = [ordered]@{
                versionCode = $vCode
                versionName = $vName
                apkFile     = "MyLibraryAudio.apk"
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
