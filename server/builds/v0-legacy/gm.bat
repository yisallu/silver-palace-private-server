@echo off
rem GM 存档修改器 - 一键: 解锁全部传送/存档点 + 全角色90级 + 全队满血
rem 用法: gm.bat          = 执行上述一键强化
rem       gm.bat level 60 = 只改等级(其他操作: heal / unlock / show)
echo 正在停止场景服务(保存修改需要)...
taskkill /F /IM roze-scene-server.exe >nul 2>&1
ping -n 2 127.0.0.1 >nul

echo 正在应用 GM 修改(若提示文件被占用,是在等杀毒放行,最长15分钟)...
"D:\SilverPalace\roze-build\roze-gm-editor.exe" "D:\SilverPalace\SilverPalaceServer\Server\store\gameplay\role_1337.bin" %1 %2

echo 正在重启场景服务...
start "Roze Scene Server :30003" /D "D:\SilverPalace\SilverPalaceServer\Server" "D:\SilverPalace\SilverPalaceServer\Server\roze-scene-server.exe" --concurrency 1
echo.
echo 完成。重新登录游戏后生效。
pause
