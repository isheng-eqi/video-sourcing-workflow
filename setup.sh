#!/usr/bin/env bash
# 启动器：真正的逻辑在 setup.py（macOS / Linux / Windows 共用同一份）
set -uo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR"
for c in python3 python; do
  if command -v "$c" >/dev/null 2>&1; then
    exec "$c" setup.py
  fi
done
echo "找不到 python3 / python。请先装 Python 3.9+ 再重跑。" >&2
exit 1
