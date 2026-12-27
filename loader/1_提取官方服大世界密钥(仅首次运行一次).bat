@echo off
chcp 65001 >nul
title 白银之城 1.0.1.11 - 提取官方服大世界密钥 (纯只读备份，仅首次运行一次)
cd /d "%~dp0"
python "%~dp0capture_world_keys.py"
echo.
pause
