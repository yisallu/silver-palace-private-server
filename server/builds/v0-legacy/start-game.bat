@echo off
rem Launch the game client. Turns off Windows system proxy first (the game's login breaks if requests go through a proxy).
rem Do NOT use SilverPalaceClient.exe / Launcher.exe - they connect to official servers. Use this script only.
reg add "HKCU\Software\Microsoft\Windows\CurrentVersion\Internet Settings" /v ProxyEnable /t REG_DWORD /d 0 /f >nul
start "" /D "D:\SilverPalace\SilverPalaceLauncherGlobal\Silver Palace\SilverPalace\Binaries\Win64" "red_rose.exe"
