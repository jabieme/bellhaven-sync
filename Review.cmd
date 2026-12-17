@echo off
setlocal
cd /d "%~dp0"
where py.exe >nul 2>&1
if errorlevel 1 (
    python -B launch.py
) else (
    py -3 -B launch.py
)
if errorlevel 1 pause
