#!/usr/bin/env bash
# macOS / Linux 启动研读：第一次自动建 Python 环境、装依赖，之后直接启动。Windows 用 start.bat。
set -e
cd "$(dirname "$0")"
PY="${PYTHON:-python3}"
if [ ! -x .venv/bin/python ]; then
  if ! "$PY" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
    echo "需要 Python 3.10 或更高版本（当前 $PY：$("$PY" --version 2>&1 || echo 没有找到)）。"
    echo "macOS：brew install python@3.12；Ubuntu / Debian：sudo apt install python3 python3-venv"
    exit 1
  fi
  echo "[1/2] 正在建 Python 环境…"
  "$PY" -m venv .venv || { echo "建环境失败。Ubuntu / Debian 要先装：sudo apt install python3-venv"; exit 1; }
fi
if ! cmp -s requirements.txt .venv/requirements.installed; then
  echo "[2/2] 正在装依赖…"
  .venv/bin/python -m pip install -q -r requirements.txt -i "${PIP_INDEX_URL:-https://mirrors.aliyun.com/pypi/simple/}"
  cp requirements.txt .venv/requirements.installed
fi
exec .venv/bin/python -X utf8 app.py
