@echo off
call "%~dp0start-servers.bat"
ping -n 3 127.0.0.1 >nul
call "%~dp0start-game.bat"
