@echo off
chcp 65001 >nul
cd /d "%~dp0"
python "%~dp0run_sp_direct.py" %*
pause
