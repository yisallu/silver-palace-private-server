@echo off
chcp 65001 >nul
setlocal
title 关闭白银之城本地私服
echo 正在关闭白银之城 (1.0.1.11) 本地私服后台进程...

python "%~dp0server_manager.py" stop

taskkill /F /IM roze-sdk-server.exe >nul 2>&1
taskkill /F /IM roze-dir-server.exe >nul 2>&1
taskkill /F /IM roze-scene-server.exe >nul 2>&1
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.Name -in @('python.exe','pythonw.exe') -and $_.CommandLine -match 'roze_bridge\.py' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" >nul 2>&1

echo 本地私服进程 (:30001 ~ :30005) 已全部停止。
timeout /t 2 >nul
endlocal
