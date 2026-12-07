param(
    [string]$Notes = "Latest MyLibrary Audio build with automatic network updates, M4B chapters, and shake-to-extend sleep timer.",
    [string]$WebDavPublishDir = "U:\webdav\Apps\Audiobooks"
)

$ErrorActionPreference = "Stop"
$androidRoot = Join-Path $env:LOCALAPPDATA "Android"
$sdkDir = Join-Path $androidRoot "Sdk"
$jdkDir = (Get-ChildItem (Join-Path $androidRoot "jdk17") -Directory | Select-Object -First 1).FullName
$gradleBat = Join-Path $androidRoot "gradle\gradle-8.11.1\bin\gradle.bat"

$env:JAVA_HOME = $jdkDir
$env:ANDROID_HOME = $sdkDir
$env:ANDROID_SDK_ROOT = $sdkDir
$env:PATH = "$jdkDir\bin;$sdkDir\platform-tools;$env:PATH"

Push-Location $PSScriptRoot
try {
    & $gradleBat assembleDebug --no-daemon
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
