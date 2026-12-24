<#
.SYNOPSIS
    Syncs Amazon Kindle, Kindle+ (Kindle Unlimited / Prime), Kindle Bookmarks/Highlights, and Audible Library into MyLibrary.
.DESCRIPTION
    Wrapper script for scanner/sync_amazon.py. Pass any optional arguments (e.g., `kindle`, `audible`, `matchmaker`, `ku`, `--headless`, `import-file`).
.EXAMPLE
    .\sync_amazon.ps1
    .\sync_amazon.ps1 matchmaker
    .\sync_amazon.ps1 audible
    .\sync_amazon.ps1 --headless
#>
$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Push-Location $ScriptDir
try {
    $env:PYTHONUNBUFFERED = "1"
    $VenvPython = Join-Path $ScriptDir "venv\Scripts\python.exe"
    if (Test-Path $VenvPython) {
        & $VenvPython -u "scanner/sync_amazon.py" @args
    } else {
        python -u "scanner/sync_amazon.py" @args
    }
} finally {
    Pop-Location
}

