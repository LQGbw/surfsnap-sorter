@echo off
chcp 65001 >nul
title 冲浪课程智能人像分片助手 (SurfSnap Sorter)
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [初始化] 首次运行，正在创建本地 Python 虚拟环境 .venv ...
    python -m venv .venv
)

".venv\Scripts\python.exe" -c "import fastapi, cv2, onnxruntime, rawpy, pillow_heif" >nul 2>&1
if %ERRORLEVEL% NEQ 0 (
    echo [同步依赖] 检测到新增跨平台依赖（如 HEIC/多品牌相机支持），正在自动补齐...
    ".venv\Scripts\pip.exe" install -r requirements.txt
)

".venv\Scripts\python.exe" run.py
