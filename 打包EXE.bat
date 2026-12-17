@echo off
chcp 65001 >nul
title 打包冲浪课程智能分片助手 (.exe)
cd /d "%~dp0"

echo ========================================================
echo  正在打包独立桌面版 .exe (内置离线人像模型与前端工作台)...
echo ========================================================

".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean surf_sorter.spec

if %ERRORLEVEL% EQU 0 (
    echo.
    echo [打包成功] 输出目录: "%~dp0dist\冲浪课程智能分片助手\"
    echo 您可以将该文件夹压缩为 .zip 直接发给其他摄影师，双击里面的【冲浪课程智能分片助手.exe】即可使用！
) else (
    echo.
    echo [打包失败] 请检查上方日志报错信息。
)
pause
