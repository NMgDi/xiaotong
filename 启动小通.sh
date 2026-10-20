#!/bin/bash
# 小通 · macOS / Linux 一键启动（与 启动小通.bat 等价）
cd "$(dirname "$0")"

if ! command -v python3 > /dev/null; then
  echo "[错误] 未检测到 python3，请先安装 Python 3.10+"
  exit 1
fi

if [ ! -x "backend/.venv/bin/python" ]; then
  echo "首次运行：创建虚拟环境并安装依赖（约 1-2 分钟）..."
  python3 -m venv backend/.venv
  backend/.venv/bin/pip install -q --upgrade pip
  backend/.venv/bin/pip install -q fastapi "uvicorn[standard]" httpx pydantic python-dotenv openai
fi

( cd backend && ../backend/.venv/bin/python -m uvicorn api.main:app --host 127.0.0.1 --port 9527 ) &
SERVER_PID=$!

for i in $(seq 1 40); do
  curl -sf -m 2 http://127.0.0.1:9527/health > /dev/null && break
  sleep 0.5
done

echo "小通已启动：http://127.0.0.1:9527 （访问码 xiaomeixiaotong）"
( command -v xdg-open > /dev/null && xdg-open http://127.0.0.1:9527 ) || ( command -v open > /dev/null && open http://127.0.0.1:9527 ) || true

echo "按 Ctrl+C 停止小通"
wait $SERVER_PID
