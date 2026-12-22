@echo off
chcp 65001 >nul
title 冲浪人像识别 - 多轮持续评测 Pipeline
cd /d "%~dp0"

echo ====================================================================
echo  🧪 正在运行多轮识别准确率自动对比评测 Pipeline (沙盒隔离不改正式数据)
echo ====================================================================
echo.

".venv\Scripts\python.exe" eval_benchmark.py --sweep

echo.
pause
