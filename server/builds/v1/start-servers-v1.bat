@echo off
chcp 65001 >nul
setlocal
set "MANAGER=D:\SilverPalaceLauncherGlobal\RozeLoader\server_manager.py"

echo [Roze V1] Starting local servers silently in background (:30001 ~ :30005)...
python "%MANAGER%" start
if errorlevel 1 (
    echo [Roze V1] WARNING: server_manager.py reported an issue. Check D:\SilverPalaceLauncherGlobal\RozeLoader\logs\
    exit /b 1
)
endlocal
