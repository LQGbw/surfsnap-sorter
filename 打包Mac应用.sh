#!/bin/bash
set -e
cd "$(dirname "$0")"

if [ ! -d ".venv" ]; then
  echo "未检测到 .venv，请先运行 ./启动冲浪分片助手_Mac.sh 初始化环境"
  exit 1
fi

echo "正在清理旧打包产物..."
rm -rf build dist

echo "正在使用 PyInstaller 打包 macOS 独立应用 (.app)..."
.venv/bin/pyinstaller --noconfirm surf_sorter_mac.spec

echo "✅ 打包完成！应用位于: dist/冲浪课程智能分片助手.app"
