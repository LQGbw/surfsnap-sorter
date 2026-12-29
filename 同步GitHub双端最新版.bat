@echo off
chcp 65001 >nul
title 一键同步 GitHub 最新双端代码与依赖 (Windows)
cd /d "%~dp0"

echo ========================================================
echo  正在从 GitHub (origin/main) 拉取最新双端统一代码...
echo ========================================================
git pull --rebase origin main
if %ERRORLEVEL% NEQ 0 (
    echo [提示] 直连拉取超时，正在尝试通过本机系统代理 127.0.0.1:7897 拉取...
    git -c http.proxy=http://127.0.0.1:7897 -c https.proxy=http://127.0.0.1:7897 pull --rebase origin main
)

if exist ".venv\Scripts\pip.exe" (
    echo ========================================================
    echo  正在同步最新 Python 依赖库...
    echo ========================================================
    ".venv\Scripts\pip.exe" install -r requirements.txt
)

echo.
echo ✅ Windows 端已与 GitHub (Mac/Windows 统一主干) 同步完成！重新启动程序即可生效。
pause
