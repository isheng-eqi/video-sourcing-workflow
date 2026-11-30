"""批处理公共配置与小工具。"""
import json, os, subprocess, sys, time

# 工作区根目录：默认取本文件上三级目录（tools/batch/common.py → 工作区根），可用 QT_ROOT 覆盖
ROOT = os.environ.get('QT_ROOT') or os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# 批次目录：默认 batch1，设 QT_BATCH=batch2 可切到其它批次
BATCH = os.environ.get('QT_BATCH', 'batch1')
B1 = f'{ROOT}/{BATCH}'
# 有自带解释器就用它，否则退回当前解释器
PY = os.environ.get('QT_PY') or (f'{ROOT}/.venv312/bin/python'
                                 if os.path.exists(f'{ROOT}/.venv312/bin/python') else sys.executable)
# ffmpeg 解析顺序：
#   1) QT_FFMPEG 环境变量
#   2) bin/ffmpeg.path —— setup.sh / setup.ps1 写下的真实路径（跨平台，避开软链）
#   3) bin/ffmpeg.exe 或 bin/ffmpeg
#   4) imageio-ffmpeg 自带
#   5) PATH 里的 ffmpeg
def _resolve_ffmpeg():
    env = os.environ.get('QT_FFMPEG')
    if env:
        return env
    ptr = os.path.join(ROOT, 'bin', 'ffmpeg.path')
    if os.path.isfile(ptr):
        try:
            with open(ptr, encoding='utf-8') as f:
                p = f.read().strip()
            if p and os.path.exists(p):
                return p
        except Exception:
            pass
    for name in ('ffmpeg.exe', 'ffmpeg'):
        bundled = os.path.join(ROOT, 'bin', name)
        if os.path.exists(bundled):
            return bundled
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and os.path.exists(exe):
            return exe
    except Exception:
        pass
    return 'ffmpeg'


FF = _resolve_ffmpeg()


def require_ffmpeg():
    """确认 ffmpeg 真的能跑，不行就给一句人话，而不是抛 FileNotFoundError。"""
    import shutil
    if os.path.isabs(FF):
        ok = os.path.exists(FF)
    else:
        ok = shutil.which(FF) is not None
    if not ok:
        raise SystemExit(
            f'找不到 ffmpeg（当前解析为 {FF}）。装一个即可，任选其一：\n'
            f'  1) 跑一次 bash setup.sh  或  powershell -ExecutionPolicy Bypass -File setup.ps1\n'
            f'  2) pip install imageio-ffmpeg   # 脚本会自动用它的二进制\n'
            f'  3) brew install ffmpeg  /  winget install Gyan.FFmpeg\n'
            f'  4) 用 QT_FFMPEG 指定 ffmpeg 路径')
    return FF
OCR = os.environ.get('QT_OCR') or f'{ROOT}/bin/ocr'
# cookie 只在 batch1 存一份，其它批次复用（不复制密钥文件）
CK = os.environ.get('QT_COOKIE') or f'{ROOT}/batch1/secrets/bili_cookies.txt'
MINICPM = os.environ.get('QT_MINICPM') or f'{ROOT}/models/mlx-community_MiniCPM-o-4_5-4bit'
RAW = f'{B1}/recall/raw.jsonl'
QDONE = f'{B1}/recall/queries_done.jsonl'
SELECTED = f'{B1}/recall/selected.jsonl'
FILTERED = f'{B1}/recall/filtered_all.jsonl'
SOURCES = f'{B1}/manifest/sources.jsonl'
DL = f'{B1}/manifest/downloads.jsonl'
CLIPS_RAW = f'{B1}/manifest/clips_raw.jsonl'
MEAS = f'{B1}/manifest/measure.jsonl'
MCPM = f'{B1}/manifest/minicpm.jsonl'
CLIPS = f'{B1}/manifest/clips.jsonl'
PREVIEW = f'{B1}/preview'
CLIPDIR = f'{B1}/clips'
PROGRESS = f'{B1}/logs/progress.md'

os.environ.setdefault('TMPDIR', f'{ROOT}/.tmp')


def read_jsonl(p):
    out = []
    if not os.path.exists(p):
        return out
    for l in open(p, encoding='utf-8'):
        l = l.strip()
        if not l:
            continue
        try:
            out.append(json.loads(l))
        except Exception:
            pass
    return out


def append_jsonl(p, rec):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, 'a', encoding='utf-8') as f:
        f.write(json.dumps(rec, ensure_ascii=False) + '\n')


def write_jsonl(p, recs):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        for r in recs:
            f.write(json.dumps(r, ensure_ascii=False) + '\n')
    os.replace(tmp, p)


def progress(step, text):
    """往 progress.md 追加一行带时间的进度。"""
    os.makedirs(os.path.dirname(PROGRESS), exist_ok=True)
    new = not os.path.exists(PROGRESS)
    with open(PROGRESS, 'a', encoding='utf-8') as f:
        if new:
            f.write('# 第 1 批 第 1 阶段进度\n\n')
        f.write(f"- {time.strftime('%Y-%m-%d %H:%M')} 【{step}】{text}\n")


def ff(args, **kw):
    return subprocess.run([FF, '-hide_banner', '-nostdin'] + args, capture_output=True, text=True, **kw)
