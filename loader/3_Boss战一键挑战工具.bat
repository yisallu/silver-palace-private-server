@echo off
chcp 65001 >nul
title 白银之城私服 - Boss战一键挑战工具
cd /d "%~dp0"
where pythonw >nul 2>&1
if %errorlevel%==0 (
    start "" pythonw "%~dp0boss_challenge.py"
) else (
    start "" python "%~dp0boss_challenge.py"
)
exit /b 0
