#!/usr/bin/env python3
"""把候选片段生成「能直接看片、能当场拍板」的人工审核页。

为什么需要它：审核环节如果只输出一份文本清单（BV 号 + 时间点 + 评级），用户没办法判断
——他要看画面，而且要能当场勾通过/不通过。这个脚本把切好的 mp4 变成一页可播放的 HTML。

用法：
    python tools/make_review_page.py \
        --cands out/batch_1/review_cands.json \
        --clips out/batch_1/review_cut \
        --out   out/batch_1/review.html \
        --open

候选 JSON 两种写法都接受：

A) 富结构（推荐，能放拍板问题和标准核对）：
{
  "entry": "特效：速度类-速度变快",
  "standard_note": "R2-11 四条同时成立……",
  "questions": ["2014 年算不算「2015 前后」？"],
  "candidates": [
    {"clip_id":"speed-up-001","bv_id":"BV14h411e7vu","title":"…",
     "start":22.6,"end":56.03,"rating":"S","why":"…",
     "checks":[{"k":"视觉奇观","v":"✓","why":"暖橙火光撞色"}, …],
     "risks":["插帧","黑边"],
     "alt":[{"start":10,"end":40,"label":"备选窗口 A"}]}
  ],
  "rejected": [{"bv_id":"…","title":"…","reason":"合集/混剪"}]
}

B) 平铺数组：[{"bv_id":…, "start":…, "end":…, "rating":…, "review_note":…}, …]

片段匹配：在 --clips 目录里找文件名同时含 BV 号、且含起始秒数的 mp4
（BV14h411e7vu_22.mp4 ↔ bv_id=BV14h411e7vu, start≈22）。匹配不到就嵌 B 站播放器兜底。

用户在页面上审完后点「复制审核结果」，得到 review_result.json 的内容。
"""
import argparse
import glob
import html
import json
import os
import platform
import re
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except Exception:
        pass


def load_ffmpeg():
    ptr = os.path.join(ROOT, "bin", "ffmpeg.path")
    if os.path.isfile(ptr):
        try:
            with open(ptr, encoding="utf-8") as f:
                p = f.read().strip()
            if p and os.path.exists(p):
                return p
        except Exception:
            pass
    for name in ("ffmpeg.exe", "ffmpeg"):
        cand = os.path.join(ROOT, "bin", name)
        if os.path.exists(cand):
            return cand
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and os.path.exists(exe):
            return exe
    except Exception:
        pass
    return shutil.which("ffmpeg")


def rel(p, base):
    """相对路径，且一律用正斜杠。

    Windows 上 os.path.relpath 返回反斜杠（clips\\a.mp4），写进 HTML 的 src
    后浏览器不一定能解析，可能导致视频打不开——所以这里统一转成正斜杠。
    """
    return os.path.relpath(p, base).replace(os.sep, "/").replace("\\", "/")


def mmss(v):
    try:
        s = float(v)
    except Exception:
        return str(v)
    return f"{int(s // 60)}:{s % 60:04.1f}"


def norm_cand(item, i):
    tw = item.get("time_window") or {}
    start = item.get("start", tw.get("start"))
    end = item.get("end", tw.get("end"))
    dur = item.get("duration") or tw.get("duration")
    if dur is None and start is not None and end is not None:
        try:
            dur = round(float(end) - float(start), 2)
        except Exception:
            dur = None
    return {
        "id": item.get("clip_id") or item.get("id") or item.get("bv_id") or f"item-{i}",
        "bv_id": (item.get("bv_id") or item.get("bvid") or "").strip(),
        "title": item.get("title") or "",
        "start": start, "end": end, "dur": dur,
        "rating": str(item.get("rating") or item.get("grade") or "").strip().upper(),
        "why": item.get("why") or item.get("review_note") or item.get("note") or "",
        "url": item.get("url") or "",
        "clip": item.get("clip") or item.get("file") or "",
        "checks": item.get("checks") or [],
        "risks": item.get("risks") or [],
        "alt": item.get("alt") or item.get("alternatives") or [],
    }


def find_clip(bv, start, clips_dir, index, explicit=""):
    if explicit:
        p = explicit if os.path.isabs(explicit) else os.path.join(clips_dir or "", explicit)
        if os.path.exists(p):
            return p
    if not clips_dir or not os.path.isdir(clips_dir) or not bv:
        return None
    start_i = None
    try:
        start_i = int(float(start)) if start is not None else None
    except Exception:
        start_i = None
    cands = [p for p in index if bv in os.path.basename(p)]
    if not cands:
        return None
    if start_i is not None:
        for p in cands:
            if re.search(rf"[_\-]0*{start_i}(?:[_\-.]|$)", os.path.basename(p)):
                return p
        for p in cands:
            m = re.search(r"[_\-](\d+)(?:[_\-.]|$)", os.path.basename(p))
            if m and abs(int(m.group(1)) - start_i) <= 2:
                return p
    return cands[0]


def make_poster(ff, clip, outdir, stem):
    if not ff:
        return None
    os.makedirs(outdir, exist_ok=True)
    dst = os.path.join(outdir, stem + ".jpg")
    if os.path.exists(dst):
        return dst
    rc = subprocess.run(
        [ff, "-v", "error", "-y", "-ss", "1.5", "-i", clip, "-frames:v", "1",
         "-vf", "scale=480:-2", "-q:v", "4", dst],
        capture_output=True, text=True)
    return dst if rc.returncode == 0 and os.path.exists(dst) else None


PAGE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>__TITLE__</title>
<style>
:root{--bg:#0b0d12;--card:#14171f;--line:#252a36;--fg:#e8ebf2;--dim:#8b93a7;
--ok:#2ecc71;--no:#e74c3c;--hd:#f1c40f;--s:#ff6b9d;--a:#ffa94d;--b:#4dabf7;--c:#adb5bd}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);
font:15px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif}
header{position:sticky;top:0;z-index:9;background:rgba(11,13,18,.97);
border-bottom:1px solid var(--line);padding:14px 20px;backdrop-filter:blur(8px)}
h1{font-size:17px;margin:0 0 4px}
.sub{color:var(--dim);font-size:13px}
.bar{display:flex;gap:14px;align-items:center;flex-wrap:wrap;margin-top:10px;font-size:13.5px}
.btn{cursor:pointer;border:1px solid var(--line);background:#1b1f2a;color:var(--fg);
padding:6px 14px;border-radius:7px;font-size:13px}
.btn:hover{background:#242a38}
main{padding:18px 20px 100px;max-width:1080px;margin:0 auto}
.qs{background:#151a24;border:1px solid #2d3a52;border-radius:10px;padding:12px 16px;margin-bottom:18px}
.qs h2{font-size:14px;margin:0 0 8px;color:#9fc4ff}
.qs ol{margin:0;padding-left:22px} .qs li{margin:4px 0}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;
margin-bottom:22px;overflow:hidden}
.card.pass{border-color:var(--ok)} .card.reject{border-color:var(--no)}
.card.hold{border-color:var(--hd)}
.hd{padding:12px 16px;border-bottom:1px solid var(--line)}
.ttl{font-weight:600;font-size:15px}
.meta{color:var(--dim);font-size:12.5px;margin-top:3px}
.meta a{color:#7fb0ff;text-decoration:none} .meta a:hover{text-decoration:underline}
.tag{display:inline-block;padding:1px 9px;border-radius:20px;font-size:12px;
font-weight:700;margin-right:6px}
.tag.S{background:rgba(255,107,157,.16);color:var(--s)}
.tag.A{background:rgba(255,169,77,.16);color:var(--a)}
.tag.B{background:rgba(77,171,247,.16);color:var(--b)}
.tag.C{background:rgba(173,181,189,.16);color:var(--c)}
.tag.X{background:rgba(231,76,60,.16);color:var(--no)}
.risk{display:inline-block;padding:1px 8px;border-radius:5px;font-size:11.5px;
background:rgba(241,196,15,.14);color:#f6e3a1;margin:0 6px 4px 0}
video{display:block;width:100%;max-height:520px;background:#000}
iframe{display:block;width:100%;aspect-ratio:16/9;border:0;background:#000}
.frame{padding:12px 16px}
.checks{width:100%;border-collapse:collapse;font-size:13px}
.checks td{padding:5px 8px;border-top:1px solid var(--line);vertical-align:top}
.checks td:first-child{width:150px;color:var(--dim)}
.v-ok{color:var(--ok);font-weight:700} .v-part{color:var(--hd);font-weight:700}
.v-no{color:var(--no);font-weight:700}
.why{color:#c3cad9;font-size:13.5px;white-space:pre-wrap;word-break:break-word}
.altbox{margin-top:10px;font-size:13px;color:var(--dim)}
.acts{display:flex;gap:8px;padding:12px 16px;border-top:1px solid var(--line);
flex-wrap:wrap;align-items:center;background:#101319}
.acts select,.acts input{background:#1b1f2a;color:var(--fg);border:1px solid var(--line);
border-radius:6px;padding:5px 8px;font-size:13px}
.acts input{flex:1;min-width:160px}
.btn.sel-pass{background:var(--ok);border-color:var(--ok);color:#04120a;font-weight:700}
.btn.sel-reject{background:var(--no);border-color:var(--no);color:#fff;font-weight:700}
.btn.sel-hold{background:var(--hd);border-color:var(--hd);color:#1a1400;font-weight:700}
details{margin-top:8px;background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px 16px}
summary{cursor:pointer;color:var(--dim);font-size:14px}
.rej{display:flex;gap:10px;padding:8px 0;border-top:1px solid var(--line);font-size:13px}
.rej img{width:96px;height:54px;object-fit:cover;border-radius:5px;background:#000;flex:none}
.warn{background:rgba(241,196,15,.1);border:1px solid rgba(241,196,15,.35);
color:#f6e3a1;padding:8px 12px;border-radius:8px;font-size:13px;margin:0 16px 12px}
#dock{position:fixed;left:0;right:0;bottom:0;background:rgba(11,13,18,.97);
border-top:1px solid var(--line);padding:10px 20px;display:flex;gap:12px;
align-items:center;flex-wrap:wrap;backdrop-filter:blur(8px);font-size:13px}
#dock textarea{width:100%;height:76px;margin-top:8px;background:#0f1218;color:var(--fg);
border:1px solid var(--line);border-radius:8px;padding:8px;font:12px/1.5 ui-monospace,monospace;
display:none}
footer{padding:26px 20px 110px;text-align:center;color:var(--dim);font-size:12.5px}
</style>
</head>
<body>
<header>
  <h1>__TITLE__</h1>
  <div class="sub">__SUBTITLE__</div>
  <div class="bar">
    <span>共 <b>__TOTAL__</b> 条</span>
    <span style="color:var(--ok)">通过 <b id="n-pass">0</b></span>
    <span style="color:var(--no)">不通过 <b id="n-reject">0</b></span>
    <span style="color:var(--hd)">待定 <b id="n-hold">0</b></span>
    <span style="color:var(--dim)">未表态 <b id="n-none">__TOTAL__</b></span>
  </div>
</header>
<main>
__QUESTIONS__
__CARDS__
__REJECTED__
</main>
<div id="dock">
  <button class="btn" id="export">复制审核结果</button>
  <button class="btn" id="download">下载 JSON</button>
  <button class="btn" id="reset">清空</button>
  <span style="color:var(--dim)">审完点「复制审核结果」，粘贴回对话即可</span>
  <textarea id="outbox" readonly></textarea>
</div>
<footer>预览片段仅供判断画面 · 你的选择保存在本机浏览器</footer>
<script>
const KEY = '__KEY__';
let state = {};
try { state = JSON.parse(localStorage.getItem(KEY) || '{}'); } catch (e) { state = {}; }
const cards = [...document.querySelectorAll('.card')];
function save() { localStorage.setItem(KEY, JSON.stringify(state)); render(); }
function collect() {
  return cards.map(c => {
    const id = c.dataset.id;
    const s = state[id] || {};
    return {
      id: id,
      bv_id: c.dataset.bv,
      suggested_rating: c.dataset.rating,
      start: c.dataset.start === '' ? null : Number(c.dataset.start),
      end: c.dataset.end === '' ? null : Number(c.dataset.end),
      decision: s.decision || 'undecided',
      rating: s.rating || '',
      note: s.note || ''
    };
  });
}
function render() {
  let p = 0, r = 0, h = 0, n = 0;
  cards.forEach(c => {
    const id = c.dataset.id, s = state[id] || {};
    const v = s.decision;
    c.classList.remove('pass', 'reject', 'hold');
    c.querySelectorAll('.acts .btn[data-v]').forEach(b => {
      b.classList.remove('sel-pass', 'sel-reject', 'sel-hold');
      if (b.dataset.v === v) {
        b.classList.add(v === 'pass' ? 'sel-pass' : v === 'reject' ? 'sel-reject' : 'sel-hold');
      }
    });
    const sel = c.querySelector('.acts select');
    if (sel && s.rating && sel.value !== s.rating) sel.value = s.rating;
    const note = c.querySelector('.acts input');
    if (note && s.note && note.value !== s.note) note.value = s.note;
    if (v === 'pass') { c.classList.add('pass'); p++; }
    else if (v === 'reject') { c.classList.add('reject'); r++; }
    else if (v === 'hold') { c.classList.add('hold'); h++; }
    else n++;
  });
  document.getElementById('n-pass').textContent = p;
  document.getElementById('n-reject').textContent = r;
  document.getElementById('n-hold').textContent = h;
  document.getElementById('n-none').textContent = n;
}
cards.forEach(c => {
  const id = c.dataset.id;
  c.querySelectorAll('.acts .btn[data-v]').forEach(b => {
    b.addEventListener('click', () => {
      state[id] = state[id] || {};
      state[id].decision = (state[id].decision === b.dataset.v) ? undefined : b.dataset.v;
      if (!state[id].decision) delete state[id].decision;
      save();
    });
  });
  const sel = c.querySelector('.acts select');
  if (sel) sel.addEventListener('change', () => {
    state[id] = state[id] || {}; state[id].rating = sel.value; save();
  });
  const note = c.querySelector('.acts input');
  if (note) note.addEventListener('input', () => {
    state[id] = state[id] || {}; state[id].note = note.value; save();
  });
});
async function pushResult(showBox) {
  const data = JSON.stringify(collect(), null, 2);
  const box = document.getElementById('outbox');
  box.value = data;
  try {
    await navigator.clipboard.writeText(data);
    document.getElementById('export').textContent = '已复制 ✓';
    setTimeout(() => { document.getElementById('export').textContent = '复制审核结果'; }, 1800);
  } catch (e) {
    if (showBox) box.style.display = 'block';
    document.getElementById('export').textContent = '复制失败，请手动全选下方文本';
  }
}
document.getElementById('export').addEventListener('click', () => pushResult(true));
document.getElementById('download').addEventListener('click', () => {
  const blob = new Blob([JSON.stringify(collect(), null, 2)], {type: 'application/json'});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'review_result.json';
  a.click();
  URL.revokeObjectURL(a.href);
});
document.getElementById('reset').addEventListener('click', () => {
  if (!confirm('清空所有选择？')) return;
  state = {}; save();
});
render();
</script>
</body>
</html>
"""


def media_block(bv, start, end, clip_rel, poster_rel, label=""):
    # 注意：不要在 f-string 的表达式部分用反斜杠——Python 3.9–3.11 会报
    # SyntaxError: f-string expression part cannot include a backslash
    # （PEP 701 到 3.12 才放开）。这里全部用字符串拼接。
    e = html.escape
    head = ('<div class="altbox">' + e(label) + "</div>") if label else ""
    if clip_rel:
        poster_attr = (' poster="' + e(poster_rel) + '"') if poster_rel else ""
        return (head
                + '<video controls preload="metadata" playsinline' + poster_attr + '>'
                + '<source src="' + e(clip_rel) + '" type="video/mp4">'
                + '你的浏览器不支持内嵌播放，<a href="' + e(clip_rel) + '">点这里直接打开</a>'
                + '</video>')
    if bv:
        t = int(float(start or 0))
        return (head
                + '<iframe src="//player.bilibili.com/player.html?bvid=' + e(bv)
                + '&t=' + str(t) + '&autoplay=0" allowfullscreen></iframe>')
    return ""


def checks_table(checks):
    if not checks:
        return ""
    rows = []
    for c in checks:
        if not isinstance(c, dict):
            continue
        v = str(c.get("v") or c.get("ok") or "")
        cls = "v-ok" if v in ("✓", "ok", "pass", "是") else \
              "v-part" if v in ("△", "part", "partial", "部分") else "v-no"
        rows.append(f'<tr><td>{html.escape(str(c.get("k") or ""))}</td>'
                    f'<td class="{cls}">{html.escape(v)}</td>'
                    f'<td>{html.escape(str(c.get("why") or ""))}</td></tr>')
    return f'<table class="checks">{"".join(rows)}</table>' if rows else ""


def card_html(c, clips, outdir, index, ff):
    e = html.escape
    bv, start, end = c["bv_id"], c["start"], c["end"]
    clip = find_clip(bv, start, clips, index, c["clip"])
    clip_rel = poster_rel = ""
    if clip:
        clip_rel = rel(clip, outdir)
        stem = re.sub(r"[^\w\-.]", "_", os.path.splitext(os.path.basename(clip))[0])
        poster = make_poster(ff, clip, os.path.join(outdir, "review_posters"), stem)
        if poster:
            poster_rel = rel(poster, outdir)

    rating = c["rating"]
    tag_cls = rating if rating in ("S", "A", "B", "C") else "X"
    tag = f'<span class="tag {tag_cls}">{e(rating)}</span>' if rating else ""

    meta = []
    if bv:
        tq = f'?t={int(float(start))}' if start is not None else ""
        meta.append(f'<a href="https://www.bilibili.com/video/{e(bv)}/{tq}" target="_blank">{e(bv)}</a>')
    if start is not None and end is not None:
        meta.append(f'{mmss(start)}–{mmss(end)}')
    if c["dur"]:
        meta.append(f'{c["dur"]}s')
    if c["url"] and not bv:
        meta.append(f'<a href="{e(c["url"])}" target="_blank">原页</a>')

    media = media_block(bv, start, end, clip_rel, poster_rel)
    alt_html = ""
    for j, a in enumerate(c["alt"]):
        try:
            as_, ae = a.get("start"), a.get("end")
        except Exception:
            continue
        ac = find_clip(bv, as_, clips, index)
        arel = rel(ac, outdir) if ac else ""
        alt_html += media_block(bv, as_, ae, arel, "",
                                a.get("label") or f"备选窗口 {j + 1}：{mmss(as_)}–{mmss(ae)}")

    warn = ""
    if not clip_rel:
        warn = ('<div class="warn">没有本地预览片段，这里嵌的是 B 站播放器（需要联网，'
                '可能受地区/登录限制）。</div>')
    risks = "".join(f'<span class="risk">{e(r)}</span>' for r in c["risks"])
    checks = checks_table(c["checks"])
    why = f'<div class="why">{e(c["why"])}</div>' if c["why"] else ""
    facts = ""
    if checks or risks or why:
        facts = f'<div class="frame">{checks}{why}'
        facts += f'<div style="margin-top:8px">{risks}</div>' if risks else ""
        facts += "</div>"

    opts = "".join(f'<option value="{r}">{r}</option>' for r in ("S", "A", "B", "C"))
    return f"""<section class="card" data-id="{e(c['id'])}" data-bv="{e(bv)}"
 data-rating="{e(rating)}" data-start="{'' if start is None else start}"
 data-end="{'' if end is None else end}">
  <div class="hd">
    <div class="ttl">{tag}{e(c['title'] or c['id'])}</div>
    <div class="meta">{' · '.join(meta)}</div>
  </div>
  {warn}{media}{facts}{alt_html}
  <div class="acts">
    <button class="btn" data-v="pass">通过</button>
    <button class="btn" data-v="reject">不通过</button>
    <button class="btn" data-v="hold">待定</button>
    <select title="评级"><option value="">评级</option>{opts}</select>
    <input type="text" placeholder="备注（可选）">
  </div>
</section>"""


def rejected_html(rejected, clips, outdir, index, ff):
    if not rejected:
        return ""
    e = html.escape
    rows = []
    for r in rejected:
        if not isinstance(r, dict):
            continue
        bv = (r.get("bv_id") or "").strip()
        clip = find_clip(bv, r.get("start"), clips, index)
        thumb = ""
        if clip:
            stem = re.sub(r"[^\w\-.]", "_", os.path.splitext(os.path.basename(clip))[0])
            p = make_poster(ff, clip, os.path.join(outdir, "review_posters"), stem)
            if p:
                thumb = f'<img src="{e(rel(p, outdir))}" alt="">'
        link = (f'<a href="https://www.bilibili.com/video/{e(bv)}/" target="_blank" '
                f'style="color:#7fb0ff">{e(bv)}</a>') if bv else ""
        rows.append(f'<div class="rej">{thumb}<div>{link} {e(r.get("title") or "")}'
                    f'<div style="color:var(--dim);margin-top:2px">'
                    f'{e(r.get("reason") or "")}</div></div></div>')
    if not rows:
        return ""
    return (f'<details><summary>不合格 {len(rows)} 条（点开查看原因）</summary>'
            f'{"".join(rows)}</details>')


def open_file(path):
    try:
        sysname = platform.system()
        if sysname == "Darwin":
            subprocess.run(["open", path], check=False)
        elif sysname == "Windows":
            os.startfile(path)  # type: ignore[attr-defined]
        else:
            subprocess.run(["xdg-open", path], check=False)
    except Exception as ex:  # noqa: BLE001
        print(f"[提示] 没能自动打开浏览器（{ex}），请手动打开：{path}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cands", required=True)
    ap.add_argument("--clips", default="")
    ap.add_argument("--out", required=True)
    ap.add_argument("--title", default="人工审核")
    ap.add_argument("--subtitle", default="")
    ap.add_argument("--open", action="store_true")
    a = ap.parse_args()

    with open(a.cands, encoding="utf-8") as f:
        raw = json.load(f)

    entry = standard_note = ""
    questions, rejected = [], []
    if isinstance(raw, dict):
        entry = raw.get("entry") or raw.get("词条") or ""
        standard_note = raw.get("standard_note") or raw.get("standard") or ""
        questions = raw.get("questions") or []
        rejected = raw.get("rejected") or []
        raw = (raw.get("candidates") or raw.get("items")
               or raw.get("clips") or [])
    items = [norm_cand(x, i) for i, x in enumerate(raw, 1)]
    if not items and not rejected:
        print("[错误] 候选与不合格都为空，没有可审核的内容")
        return 1

    index = sorted(glob.glob(os.path.join(a.clips, "*.mp4"))) if a.clips else []
    ff = load_ffmpeg()
    outdir = os.path.dirname(os.path.abspath(a.out)) or "."
    os.makedirs(outdir, exist_ok=True)

    cards = [card_html(c, a.clips, outdir, index, ff) for c in items]
    n_clip = sum(1 for c in items
                 if find_clip(c["bv_id"], c["start"], a.clips, index, c["clip"]))

    q_block = ""
    if questions:
        lis = "".join(f"<li>{html.escape(str(q))}</li>" for q in questions)
        q_block = (f'<div class="qs"><h2>需要你拍板（看完片再定）</h2>'
                   f'<ol>{lis}</ol></div>')

    sub = a.subtitle or " ".join(x for x in [
        entry,
        (standard_note[:80] + "…") if len(standard_note) > 80 else standard_note,
        f"本地预览片段 {n_clip}/{len(items)} 条",
    ] if x)

    # localStorage 的键用「批次目录/文件名」这种相对标识，不写绝对路径：
    # 页面搬走或发给别人时不会带出本机路径，且同一批次的键保持稳定。
    key = "review:" + os.path.basename(outdir) + "/" + os.path.basename(a.out)
    page = (PAGE.replace("__TITLE__", html.escape(a.title))
                .replace("__SUBTITLE__", sub)
                .replace("__TOTAL__", str(len(items)))
                .replace("__QUESTIONS__", q_block)
                .replace("__CARDS__", "\n".join(cards))
                .replace("__REJECTED__", rejected_html(rejected, a.clips, outdir, index, ff))
                .replace("__KEY__", key.replace("\\", "\\\\").replace("'", "\\'")))
    with open(a.out, "w", encoding="utf-8") as f:
        f.write(page)

    print(f"[OK] 审核页已生成：{a.out}")
    print(f"     候选 {len(items)} 条 · 有本地片段 {n_clip} 条 · 不合格 {len(rejected)} 条"
          f" · 拍板问题 {len(questions)} 条")
    if a.open:
        open_file(os.path.abspath(a.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
