@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
python "%~dp0sp_agent_ctl.py" profile restore
echo.
pause
