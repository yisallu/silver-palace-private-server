@echo off
chcp 65001 >nul
setlocal
title 白银之城 (1.0.1.11) 本地私服一键启动器
set "LOADER_DIR=%~dp0"
set "INST_BIN=%LOADER_DIR%ClientInstance\SilverPalace\Binaries\Win64"
set "PATCH_PAK=%LOADER_DIR%ClientInstance\SilverPalace\Saved\Paks\BaseResource\pakchunk0-Base-ScriptRelease-WindowsClient_99_P.pak"

echo ============================================================
echo   白银之城 Silver Palace (1.0.1.11) 本地私服一键启动器
echo ============================================================

python -c "import os,sys; p1,p2=sys.argv[1],sys.argv[2]; sys.exit(0 if (os.path.exists(p2) and os.path.getmtime(p2)>=os.path.getmtime(p1)) else 1)" "%LOADER_DIR%build_roze_patch.py" "%PATCH_PAK%"
if errorlevel 1 (
    echo [初始化] 正在构建/更新隔离客户端补丁包...
    python "%LOADER_DIR%build_roze_patch.py"
    if errorlevel 1 (
        echo [错误] 隔离客户端实例构建失败！
        pause
        exit /b 1
    )
)

python "%LOADER_DIR%capture_world_keys.py" --dry-run
echo.

echo [1/2] 正在后台静默启动本地 Roze V1 服务端与网关 ^(:30001 ~ :30005，无额外弹窗^)...
python "%LOADER_DIR%server_manager.py" start
if errorlevel 1 (
    echo [错误] 本地私服后台启动失败，请查看 "%LOADER_DIR%logs\" 日志！
    pause
    exit /b 1
)

echo [2/2] 正在启动新版客户端隔离实例 ^(官方原目录 100%% 零改动^)...
set "NO_PROXY=127.0.0.1,localhost"
set "no_proxy=127.0.0.1,localhost"
set "HTTP_PROXY="
set "HTTPS_PROXY="
set "http_proxy="
set "https_proxy="

start "" /D "%INST_BIN%" "%INST_BIN%\SilverPalaceClient-Win64-Shipping.exe" SilverPalace -Key=yWBbJkCm0QZLR6m09F+E4gD7aCv/Ltz+UWA5nj93P6NJNdhKlhM3TMnRcXRlTQms -ClickId= --log-level=info

echo.
echo [已启动] 游戏客户端已拉起！服务端已在后台静默运行（无多余终端窗口）。
echo          如需停止后台服务端，请运行《关闭私服.bat》。
timeout /t 3 >nul
endlocal
