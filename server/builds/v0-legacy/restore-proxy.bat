@echo off
rem Re-enable Windows system proxy (run this after playing if you need your proxy back)
reg add "HKCU\Software\Microsoft\Windows\CurrentVersion\Internet Settings" /v ProxyEnable /t REG_DWORD /d 1 /f >nul
echo System proxy re-enabled.
ping -n 2 127.0.0.1 >nul
