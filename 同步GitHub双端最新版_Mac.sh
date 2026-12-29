#!/bin/bash
set -e
cd "$(dirname "$0")"

echo "========================================================"
echo " 正在从 GitHub (origin/main) 拉取最新双端统一代码..."
echo "========================================================"
git pull --rebase origin main

if [ -x ".venv/bin/pip" ]; then
  echo "========================================================"
  echo " 正在同步最新 Python 依赖库..."
  echo "========================================================"
  .venv/bin/pip install -r requirements.txt
fi

echo ""
echo "✅ macOS 端已与 GitHub (Mac/Windows 统一主干) 同步完成！重新启动程序即可生效。"
