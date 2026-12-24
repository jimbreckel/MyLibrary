@echo off
setlocal
pushd "%~dp0"
set PYTHONUNBUFFERED=1
if exist "%~dp0venv\Scripts\python.exe" (
    "%~dp0venv\Scripts\python.exe" -u scanner\sync_amazon.py %*
) else (
    python -u scanner\sync_amazon.py %*
)
popd

