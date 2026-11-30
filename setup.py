#!/usr/bin/env python3
"""视频素材采集 · 环境自举与自检（跨平台，macOS / Linux / Windows 共用一份）。

用法：
    python setup.py          # Windows
    python3 setup.py         # macOS / Linux

做四件事：
  1. 检查 Python 版本（≥3.9）
  2. 建好 .tmp/ out/ batch1/secrets/ 目录
  3. 确保 ffmpeg 可用：已有就复用，没有就装到仓库内的 .venv，并把真实路径写进 bin/ffmpeg.path
  4. 跑脚本自检 + 一次匿名搜索联网自检

不动系统 Python、不改 PATH、不写注册表。重复执行是安全的。
"""
import os
import platform
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.abspath(__file__))
IS_WIN = platform.system() == "Windows"
PY = sys.executable

# Windows 控制台默认可能不是 UTF-8，打印中文会炸
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except Exception:
        pass

failed = []
warned = []


def ok(msg):
    print(f"  [OK] {msg}")


def info(msg):
    print(f"  [..] {msg}")


def warn(msg):
    print(f"  [!!] {msg}")
    warned.append(msg)


def bad(msg):
    print(f"  [XX] {msg}")
    failed.append(msg)


def run(cmd, **kw):
    """跑命令，返回 (returncode, stdout+stderr)。不抛异常。

    强制子进程用 UTF-8 输出并按 UTF-8 解码：Windows 上仓库路径常带中文
    （如 C:\\Users\\张三\\Desktop\\...），用系统默认编码解码会把路径弄坏。
    """
    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")
    kw.setdefault("env", env)
    try:
        p = subprocess.run(cmd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace",
                           timeout=180, **kw)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except FileNotFoundError:
        return 127, "not found"
    except subprocess.TimeoutExpired:
        return 124, "timeout"
    except Exception as e:  # noqa: BLE001
        return 1, str(e)


def venv_python():
    return os.path.join(ROOT, ".venv", "Scripts" if IS_WIN else "bin",
                        "python.exe" if IS_WIN else "python")


def ffmpeg_works(path):
    if not path:
        return False
    if os.path.isabs(path):
        if not os.path.exists(path):
            return False
        rc, _ = run([path, "-version"])
        return rc == 0
    return shutil.which(path) is not None


def find_ffmpeg():
    """按优先级找现成的 ffmpeg，返回路径字符串。找不到返回 None。"""
    # 1) 环境变量
    env = os.environ.get("QT_FFMPEG")
    if env and ffmpeg_works(env):
        return env
    # 2) setup 之前写下的路径文件
    ptr = os.path.join(ROOT, "bin", "ffmpeg.path")
    if os.path.isfile(ptr):
        try:
            with open(ptr, encoding="utf-8") as f:
                p = f.read().strip()
            if p and ffmpeg_works(p):
                return p
        except Exception:
            pass
    # 3) 仓库内 bin/
    for name in ("ffmpeg.exe", "ffmpeg"):
        cand = os.path.join(ROOT, "bin", name)
        if os.path.exists(cand) and ffmpeg_works(cand):
            return cand
    # 4) imageio-ffmpeg（可能已装在当前解释器或仓库 .venv 里）
    for pyexe in (PY, venv_python()):
        if not os.path.exists(pyexe):
            continue
        rc, out = run([pyexe, "-c",
                       "import imageio_ffmpeg;print(imageio_ffmpeg.get_ffmpeg_exe())"])
        if rc == 0 and out.strip().endswith((".exe", "ffmpeg", "ffmpeg.exe")):
            cand = out.strip().splitlines()[-1].strip()
            if ffmpeg_works(cand):
                return cand
    # 5) PATH
    if shutil.which("ffmpeg"):
        return "ffmpeg"
    return None


def install_ffmpeg():
    """在仓库内建 .venv 装 imageio-ffmpeg，返回它的 ffmpeg 路径。"""
    vp = venv_python()
    if not os.path.exists(vp):
        info("创建仓库内虚拟环境 .venv")
        rc, out = run([PY, "-m", "venv", os.path.join(ROOT, ".venv")])
        if rc != 0 or not os.path.exists(vp):
            bad(f"创建 .venv 失败：{out.strip()[:200]}")
            return None
    info("用 pip 装 imageio-ffmpeg（只装在仓库内，不动系统）")
    rc, out = run([vp, "-m", "pip", "install", "-q",
                   "--disable-pip-version-check", "imageio-ffmpeg"])
    if rc != 0:
        bad(f"pip 装 imageio-ffmpeg 失败：{out.strip()[:200]}")
        return None
    rc, out = run([vp, "-c",
                   "import imageio_ffmpeg;print(imageio_ffmpeg.get_ffmpeg_exe())"])
    if rc != 0:
        bad("装上了 imageio-ffmpeg 但取不到二进制路径")
        return None
    exe = out.strip().splitlines()[-1].strip()
    if not os.path.exists(exe):
        bad(f"取到的 ffmpeg 路径不存在：{exe}")
        return None
    return exe


def write_ffmpeg_path(exe):
    """把真实路径写进 bin/ffmpeg.path。跨平台，不依赖软链权限。"""
    bindir = os.path.join(ROOT, "bin")
    os.makedirs(bindir, exist_ok=True)
    with open(os.path.join(bindir, "ffmpeg.path"), "w", encoding="utf-8") as f:
        f.write(exe)
    # 非 Windows 顺手做个软链，方便人手动敲；失败无所谓
    if not IS_WIN:
        link = os.path.join(bindir, "ffmpeg")
        try:
            if os.path.islink(link) or os.path.exists(link):
                os.remove(link)
            os.symlink(exe, link)
        except Exception:
            pass


def main():
    print("== 视频素材采集 · 环境自检 ==")
    print(f"系统：{platform.system()} {platform.machine()} | Python {platform.python_version()}")
    print(f"仓库目录：{ROOT}")
    print()

    # ---------- 1. Python ----------
    print("[1/4] Python")
    if sys.version_info < (3, 9):
        bad(f"Python {platform.python_version()} 太旧，需要 3.9+")
    else:
        ok(f"Python {platform.python_version()}")

    # ---------- 2. 目录 ----------
    print()
    print("[2/4] 目录")
    for d in (".tmp", "out", os.path.join("batch1", "secrets")):
        try:
            os.makedirs(os.path.join(ROOT, d), exist_ok=True)
            ok(d)
        except Exception as e:  # noqa: BLE001
            bad(f"{d} 创建失败：{e}")

    # ---------- 3. ffmpeg ----------
    print()
    print("[3/4] ffmpeg")
    ff = find_ffmpeg()
    if ff:
        src = "PATH" if ff == "ffmpeg" else ff
        ok(f"已有 ffmpeg：{src}")
    else:
        info("没有 ffmpeg，正在装到仓库内")
        exe = install_ffmpeg()
        if exe:
            write_ffmpeg_path(exe)
            ok(f"已装好 ffmpeg：{exe}")
            ff = exe
        else:
            bad("ffmpeg 没装成。手动装一个后重跑本脚本：\n"
                "       macOS   brew install ffmpeg\n"
                "       Windows winget install Gyan.FFmpeg\n"
                "       Linux   apt install ffmpeg / dnf install ffmpeg")

    # ---------- 4. 脚本自检 + 联网自检 ----------
    print()
    print("[4/4] 脚本自检")
    for script in ("tools/search.py", os.path.join("tools", "batch", "export_prores.py")):
        rc, out = run([PY, os.path.join(ROOT, script), "--help"])
        if rc == 0:
            ok(script)
        else:
            bad(f"{script} 跑不起来：{out.strip()[:200]}")

    print()
    print("[联网] 匿名搜索 1 页（不需要 cookie）")
    tmpdir = tempfile.mkdtemp(prefix="vsw_smoke_")
    outfile = os.path.join(tmpdir, "smoke.jsonl")
    rc, _ = run([PY, os.path.join(ROOT, "tools", "search.py"),
                 "--track", "SMOKE", "--query", "测试", "--pages", "1", "--out", outfile])
    try:
        n = sum(1 for _ in open(outfile, encoding="utf-8")) if os.path.exists(outfile) else 0
    except Exception:
        n = 0
    shutil.rmtree(tmpdir, ignore_errors=True)
    if n > 0:
        ok(f"B 站搜索接口可用，返回 {n} 条")
    else:
        warn("联网自检没过。可能是没网、被风控、或平台接口变动。")
        warn("其余环境已就绪，联网恢复后可直接用。")

    # ---------- 结论 ----------
    print()
    if not failed:
        if not warned:
            print("== 全部就绪 ==")
        else:
            print("== 可用，但有提醒（见上面的 [!!] ）==")
        print()
        print("下一步：让 agent 读 RUNBOOK.md 开始；它会在开工前问你 4 个问题。")
        return 0
    print("== 有硬性问题，按上面的提示处理后重跑 ==")
    return 1


if __name__ == "__main__":
    sys.exit(main())
