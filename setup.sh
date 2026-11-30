#!/usr/bin/env bash
# 视频素材采集 · 环境自举与自检
#
# 用法：  bash setup.sh
# 作用：  把「跑这套工作流需要的环境」一次性摆好，重复执行是安全的。
#         不动系统 Python、不改 PATH，所有东西都留在仓库目录内。
set -uo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"
OK=0
WARN=0
fail() { printf '  \033[31m✗\033[0m %s\n' "$1"; OK=1; }
warn() { printf '  \033[33m!\033[0m %s\n' "$1"; WARN=1; }
pass() { printf '  \033[32m✓\033[0m %s\n' "$1"; }

echo "== 视频素材采集 · 环境自检 =="
echo "仓库目录：$ROOT"
echo

# ---------- 1. Python ----------
echo "[1/5] Python"
if ! command -v python3 >/dev/null 2>&1; then
  fail "找不到 python3。装一个 Python 3.9+ 再来。"
else
  PYV="$(python3 -c 'import sys;print("%d.%d"%sys.version_info[:2])' 2>/dev/null)"
  if python3 -c 'import sys;raise SystemExit(0 if sys.version_info>=(3,9) else 1)' 2>/dev/null; then
    pass "python3 $PYV"
  else
    fail "python3 版本 $PYV 太旧，需要 3.9+"
  fi
fi

# ---------- 2. 目录 ----------
echo
echo "[2/5] 目录"
mkdir -p .tmp out batch1/secrets 2>/dev/null
for d in .tmp out batch1/secrets; do
  [ -d "$d" ] && pass "$d" || fail "$d 创建失败"
done

# ---------- 3. ffmpeg ----------
echo
echo "[3/5] ffmpeg"
FF_READY=0
if [ -x bin/ffmpeg ] && bin/ffmpeg -version >/dev/null 2>&1; then
  pass "bin/ffmpeg（$(bin/ffmpeg -version 2>/dev/null | head -1 | cut -d' ' -f1-3)）"
  FF_READY=1
elif command -v ffmpeg >/dev/null 2>&1; then
  pass "PATH 里的 ffmpeg（$(ffmpeg -version 2>/dev/null | head -1 | cut -d' ' -f1-3)）"
  FF_READY=1
else
  printf '  \033[36m·\033[0m 没有 ffmpeg，正在用 pip 装 imageio-ffmpeg（只装在仓库内的 .venv，不动系统）\n'
  if python3 -m venv .venv >/dev/null 2>&1 \
     && ./.venv/bin/pip install -q --disable-pip-version-check imageio-ffmpeg >/dev/null 2>&1; then
    FF_BIN="$(./.venv/bin/python -c 'import imageio_ffmpeg;print(imageio_ffmpeg.get_ffmpeg_exe())' 2>/dev/null)"
    if [ -n "${FF_BIN:-}" ] && [ -f "$FF_BIN" ]; then
      mkdir -p bin
      ln -sf "$FF_BIN" bin/ffmpeg
      if bin/ffmpeg -version >/dev/null 2>&1; then
        pass "已装好 bin/ffmpeg → $(basename "$FF_BIN")"
        FF_READY=1
      else
        fail "bin/ffmpeg 链过去跑不起来"
      fi
    else
      fail "imageio-ffmpeg 装上了但取不到二进制路径"
    fi
  else
    fail "pip 装 imageio-ffmpeg 失败（可能没网或被墙）。手动装 ffmpeg 后重跑本脚本。"
  fi
fi

# ---------- 4. 脚本可执行 ----------
echo
echo "[4/5] 脚本自检"
if python3 tools/search.py --help >/dev/null 2>&1; then
  pass "tools/search.py"
else
  fail "tools/search.py 跑不起来"
fi
if python3 tools/batch/export_prores.py --help >/dev/null 2>&1; then
  pass "tools/batch/export_prores.py"
else
  fail "tools/batch/export_prores.py 跑不起来"
fi

# ---------- 5. 联网自检（匿名搜索，1 页） ----------
echo
echo "[5/5] 联网自检（匿名搜索 1 页，不需要 cookie）"
SMOKE="$(mktemp -t quicksmoke)"
if python3 tools/search.py --track SMOKE --query "测试" --pages 1 --out "$SMOKE" >/dev/null 2>&1 \
   && [ -s "$SMOKE" ]; then
  pass "B 站搜索接口可用，返回 $(wc -l < "$SMOKE" | tr -d ' ') 条"
else
  warn "联网自检没过。可能是没网、被风控、或平台接口变动。"
  warn "其余环境已就绪，联网恢复后可直接用。"
fi
rm -f "$SMOKE"

# ---------- 结论 ----------
echo
if [ "$OK" -eq 0 ]; then
  if [ "$WARN" -eq 0 ]; then
    echo "== 全部就绪 =="
  else
    echo "== 可用，但有提醒（见上面的 ! ）=="
  fi
  echo
  echo "下一步：让 agent 读 RUNBOOK.md 开始；它会在开工前问你 4 个问题。"
  exit 0
else
  echo "== 有硬性问题，按下面对应项处理后重跑：bash setup.sh =="
  exit 1
fi
