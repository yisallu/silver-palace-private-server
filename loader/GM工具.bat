@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion
title 白银之城 (1.0.1.11) Roze V1 GM 存档编辑器

set "SERVER_DIR=D:\SilverPalace\SilverPalaceServerV1"
set "GM_EXE=%SERVER_DIR%\roze-gm-editor.exe"
set "SAVE_DIR=%SERVER_DIR%\store_v1\gameplay"

if not exist "%GM_EXE%" (
    echo [错误] 未找到 GM 编辑器: "%GM_EXE%"
    pause
    exit /b 1
)

set "SAVE_FILE="
for %%F in ("%SAVE_DIR%\role_*.bin") do (
    set "SAVE_FILE=%%~fF"
)

if "%SAVE_FILE%"=="" (
    echo [提示] 尚未在 "%SAVE_DIR%" 找到角色存档 ^(role_*.bin^)。
    echo 请先启动一次私服并登录角色生成初始存档后再使用 GM 工具！
    pause
    exit /b 0
)

:menu
cls
echo ============================================================
echo   白银之城 (1.0.1.11) Roze V1 GM 存档修改工具
echo   当前存档: %SAVE_FILE%
echo   注意: 修改存档前建议先退出游戏并运行《关闭私服.bat》
echo ============================================================
echo   [1] 查看当前角色与存档状态 (show)
echo   [2] 一键全满：解锁全部传送点 + 全角色 80 级满破 + 满血 (all)
echo   [3] 解锁全部存档点与传送点 (unlock)
echo   [4] 全队恢复满血 (heal)
echo   [5] 自定义设置全角色等级 (level 1-80)
echo   [0] 退出
echo ============================================================
set /p "CHOICE=请输入选项编号 [0-5]: "

if "%CHOICE%"=="1" (
    "%GM_EXE%" "%SAVE_FILE%" show
    pause
    goto menu
)
if "%CHOICE%"=="2" (
    call "%~dp0关闭私服.bat" >nul
    "%GM_EXE%" "%SAVE_FILE%" all
    pause
    goto menu
)
if "%CHOICE%"=="3" (
    call "%~dp0关闭私服.bat" >nul
    "%GM_EXE%" "%SAVE_FILE%" unlock
    pause
    goto menu
)
if "%CHOICE%"=="4" (
    call "%~dp0关闭私服.bat" >nul
    "%GM_EXE%" "%SAVE_FILE%" heal
    pause
    goto menu
)
if "%CHOICE%"=="5" (
    set /p "LVL=请输入目标等级 (1-80): "
    call "%~dp0关闭私服.bat" >nul
    "%GM_EXE%" "%SAVE_FILE%" level !LVL!
    pause
    goto menu
)
if "%CHOICE%"=="0" exit /b 0
goto menu
