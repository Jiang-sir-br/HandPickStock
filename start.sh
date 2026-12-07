#!/usr/bin/env bash
# 手绘形态选股 · 启动脚本（macOS / Linux / Git Bash）
set -u
cd "$(dirname "$0")"

PORT="${1:-8000}"

echo "=========================================="
echo "   手绘形态选股"
echo "=========================================="
echo

# ---------- 1. 找 python ----------
PY=""
for c in python3 python; do
  if command -v "$c" >/dev/null 2>&1; then
    PY="$c"
    break
  fi
done

if [ -z "$PY" ]; then
  echo "[错误] 找不到 python3"
  echo "请安装 Python 3.11+ 后重试"
  exit 1
fi
echo "[1/3] python  $PY ($($PY --version 2>&1))"

# ---------- 2. 检查依赖 ----------
if ! "$PY" -c "import numpy" >/dev/null 2>&1; then
  echo
  echo "[错误] 缺少 numpy（本项目唯一依赖）"
  echo "  $PY -m pip install -r requirements.txt"
  echo
  echo "如果 pip 连不上索引，用离线 wheel："
  echo "  $PY -m pip install --no-index --no-deps .wheels/numpy-*.whl"
  exit 1
fi
echo "[2/3] 依赖    OK"

# ---------- 3. 端口 ----------
if command -v lsof >/dev/null 2>&1 && lsof -i ":$PORT" -sTCP:LISTEN >/dev/null 2>&1; then
  echo "[3/3] 端口 $PORT 已被占用"
  echo "  可能服务已经在跑：http://127.0.0.1:$PORT"
  echo "  换端口启动：./start.sh 8010"
  exit 0
fi
echo "[3/3] 端口    $PORT 可用"

echo
echo "------------------------------------------"
echo "  浏览器会自动打开，Ctrl+C 停止服务"
echo "------------------------------------------"
echo

exec "$PY" -m backend.server --port "$PORT" --open
