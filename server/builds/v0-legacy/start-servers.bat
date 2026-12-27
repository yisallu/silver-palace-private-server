@echo off
rem Roze private server launcher (no ads)
set "SRV=D:\SilverPalace\SilverPalaceServer\Server"

start "Roze SDK Server :30001" /D "%SRV%" "%SRV%\roze-sdk-server.exe" --concurrency 1
start "Roze DIR Server :30002" /D "%SRV%" "%SRV%\roze-dir-server.exe" --concurrency 1
start "Roze Scene Server :30003" /D "%SRV%" "%SRV%\roze-scene-server.exe" --concurrency 1

echo Waiting for ports...
ping -n 4 127.0.0.1 >nul
netstat -ano | findstr ":30001 :30002 :30003" | findstr "LISTENING"
echo.
echo 3 x LISTENING above = all servers OK. Keep the 3 windows open while playing.
