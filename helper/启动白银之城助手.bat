@echo off
chcp 65001 >nul
setlocal

:: Auto-elevate to Administrator so SendInput works reliably with elevated game windows
net session >nul 2>&1
if %errorlevel% neq 0 (
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)

cd /d "%~dp0"

:: Prefer pythonw (no console window), fall back to python
where pythonw >nul 2>&1
if %errorlevel% equ 0 (
    start "" pythonw "%~dp0main.py"
) else (
    start "" python "%~dp0main.py"
)
exit /b
