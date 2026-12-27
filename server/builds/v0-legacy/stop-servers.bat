@echo off
taskkill /F /IM roze-sdk-server.exe /IM roze-dir-server.exe /IM roze-scene-server.exe >nul 2>&1
echo Servers stopped.
ping -n 2 127.0.0.1 >nul
