#!/usr/bin/env bash
# 交付前离线自检：单元/API 测试 + 两跳错窗实测断言。
# HTTP / 前端冒烟需先起服务，见 README「测试与实测」。
set -euo pipefail
cd "$(dirname "$0")/.."

if [ -x ".venv/bin/python" ]; then
  PY=".venv/bin/python"
else
  PY="python3"
fi

echo "== 1/2 单元与 API 测试 =="
"$PY" -m unittest discover -s tests

echo "== 2/2 两跳错窗实测脚本 =="
"$PY" scripts/verify_demo.py | tail -6

echo "CHECK_ALL_OK"
