#!/bin/bash
set -e
cd "$(dirname "$0")"

if [ ! -d ".venv" ]; then
  echo "首次运行，正在创建 Python 虚拟环境并安装依赖..."
  python3 -m venv .venv
  if [ -f "/etc/ssl/cert.pem" ]; then
    .venv/bin/pip install --cert /etc/ssl/cert.pem -r requirements.txt
  else
    .venv/bin/pip install -r requirements.txt
  fi
fi

echo "🏄 正在启动冲浪课程智能分片助手 (macOS)..."
.venv/bin/python run.py
