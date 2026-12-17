@echo off
chcp 65001 >nul
title 冲浪课程智能人像分片助手
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" run.py
) else (
    echo [错误] 未找到虚拟环境 .venv，请确认已安装依赖。
    pause
)
