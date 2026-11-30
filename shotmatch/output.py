"""Merge matched shots into source segments, export tables, and cut clips."""
from __future__ import annotations

import csv
import json
import os
import subprocess
from dataclasses import asdict, dataclass, field

from . import media
from .index import Index
from .match import MatchParams, QueryData, Shot


@dataclass
class Segment:
    query: str
    q_f0: int
    q_f1: int            # exclusive
    q_t0: float
    q_t1: float          # end time (exclusive) in the query
    source: str
    src_f0: int
    src_f1: int          # exclusive
    src_t0: float
    src_t1: float        # exclusive: start time of the frame after the last one
    speed: float
    mirrored: bool
    score: float
    status: str
    shots: int = 1
    clip: str = ""
    src_fps: float = 0.0
    note: str = ""
    ambiguity: int = 0   # source frames the start may be off by (crop + pan); 0 = exact
    pixel: float = 0.0   # thumbnail NCC after alignment (length-weighted over merged shots)
    extra: dict = field(default_factory=dict)


def _continues(prev: Shot, sh: Shot, q: QueryData, index: Index, p: MatchParams) -> bool:
    """sh lies on prev's source line (same source, mirror, speed; no frame jump)."""
    if prev.source is None or sh.source is None or prev.source != sh.source or prev.mirrored != sh.mirrored:
        return False
    if abs(prev.speed - sh.speed) >= 0.03:
        return False
    fps_s = index.sources[sh.source]["fps"]
    pred = prev.speed * q.times[sh.q_start] + prev.offset
    return abs(pred - (sh.speed * q.times[sh.q_start] + sh.offset)) * fps_s <= p.merge_gap * max(1.0, sh.speed)


def _relabel(shots: list[Shot], q: QueryData, index: Index, p: MatchParams) -> None:
    """Line-consistency fixes before merging.

    - A 'low' piece that continues a matched neighbour's line is matched: the
      neighbour already confirmed the source position (pixel scores fail on
      dark / flat frames even when the position is right).
    - A short piece (<= max_bridge frames) whose two neighbours lie on one
      common line is put on that line, whatever it matched on its own: a few
      frames rarely outweigh the evidence on both sides.
    """
    for i, sh in enumerate(shots):
        if sh.status == "low":
            for j in (i - 1, i + 1):
                if 0 <= j < len(shots) and shots[j].status == "matched" and (
                        _continues(shots[j], sh, q, index, p) if j < i else _continues(sh, shots[j], q, index, p)):
                    sh.status, sh.note = "matched", (sh.note + " line").strip()
                    break
    for i in range(1, len(shots) - 1):
        a, sh, b = shots[i - 1], shots[i], shots[i + 1]
        if sh.q_end - sh.q_start > p.max_bridge or a.status != "matched" or b.status != "matched":
            continue
        if not _continues(a, b, q, index, p) or _continues(a, sh, q, index, p):
            continue
        src = index.sources[a.source]
        stimes = media.frame_times(src["path"])
        sh.source, sh.speed, sh.offset, sh.mirrored = a.source, a.speed, a.offset, a.mirrored
        f0 = media.nearest_frame(stimes, a.speed * q.times[sh.q_start] + a.offset)
        fl = media.nearest_frame(stimes, a.speed * q.times[sh.q_end - 1] + a.offset)
        sh.src_f0, sh.src_f1 = f0, fl + 1
        sh.src_t0 = float(stimes[f0])
        sh.src_t1 = float(stimes[sh.src_f1]) if sh.src_f1 < len(stimes) else float(stimes[-1] + 1 / src["fps"])
        sh.score = min(a.score, b.score)
        sh.status, sh.note = "matched", (sh.note + " bridge").strip()


def merge_shots(shots: list[Shot], q: QueryData, index: Index, p: MatchParams) -> list[Segment]:
    _relabel(shots, q, index, p)
    segs: list[Segment] = []
    last: list[Shot] = []  # last Shot of each Segment
    qdur = 1.0 / q.info.fps if q.info.fps else 0.04
    for sh in shots:
        q_t1 = float(q.times[sh.q_end]) if sh.q_end < len(q.times) else float(q.times[-1] + qdur)
        if sh.source is None:
            segs.append(Segment(q.path, sh.q_start, sh.q_end, sh.q_t0, q_t1, "", 0, 0, 0, 0, 1.0, False,
                                0.0, "unmatched"))
            last.append(sh)
            continue
        src = index.sources[sh.source]
        prev = segs[-1] if segs else None
        if (prev and prev.status == sh.status == "matched" and _continues(last[-1], sh, q, index, p)
                and sh.src_f0 >= prev.src_f0):
            w0, w1 = prev.q_f1 - prev.q_f0, sh.q_end - sh.q_start
            prev.score = (prev.score * w0 + sh.score * w1) / (w0 + w1)
            prev.pixel = (prev.pixel * w0 + sh.pixel * w1) / (w0 + w1)
            prev.q_f1, prev.q_t1 = sh.q_end, q_t1
            prev.src_f1, prev.src_t1 = max(prev.src_f1, sh.src_f1), max(prev.src_t1, sh.src_t1)
            prev.shots += 1
            prev.ambiguity = max(prev.ambiguity, getattr(sh, "ambiguity", 0))
            if getattr(sh, "ambiguity", 0) and sh.note and sh.note not in prev.note:
                prev.note = (prev.note + " " + sh.note).strip()
            last[-1] = sh
            continue
        segs.append(Segment(q.path, sh.q_start, sh.q_end, sh.q_t0, q_t1, src["path"], sh.src_f0, sh.src_f1,
                            sh.src_t0, sh.src_t1, sh.speed, sh.mirrored, sh.score, sh.status,
                            src_fps=src["fps"], note=sh.note, ambiguity=getattr(sh, "ambiguity", 0), pixel=sh.pixel))
        last.append(sh)
    return segs


def cut_clip(seg: Segment, out_path: str, crf: int = 16, preset: str = "medium", audio: bool = True) -> None:
    """Frame-accurate re-encoded cut of [src_f0, src_f1) from the source."""
    frames = seg.src_f1 - seg.src_f0
    fps = seg.src_fps or media.probe(seg.source).fps
    ss = max(0.0, seg.src_t0 - 0.3 / fps)
    dur = seg.src_t1 - seg.src_t0
    cmd = [media.ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y",
           "-ss", f"{ss:.6f}", "-i", seg.source,
           "-map", "0:v:0", "-frames:v", str(frames),
           "-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p",
           "-fps_mode", "passthrough"]
    if audio:
        cmd += ["-map", "0:a:0?", "-c:a", "aac", "-b:a", "256k", "-af", f"atrim=duration={dur:.6f}"]
    cmd += ["-movflags", "+faststart", out_path]
    subprocess.run(cmd, check=True)


def clip_name(seg: Segment, i: int) -> str:
    q = os.path.splitext(os.path.basename(seg.query))[0]
    s = os.path.splitext(os.path.basename(seg.source))[0]
    tc = media.hms(seg.src_t0).replace(":", "-")
    return f"{q}_{i + 1:03d}__{s}_{tc}.mp4"


def _review(s: Segment) -> str:
    """Why a person should look at this row, or empty."""
    if s.status == "low":
        return "相似度低"
    if s.status == "matched" and s.ambiguity:
        return f"起点可能偏±{s.ambiguity}帧"
    return ""


def write_tables(segs: list[Segment], out_dir: str, stem: str) -> tuple[str, str]:
    os.makedirs(out_dir, exist_ok=True)
    jpath = os.path.join(out_dir, stem + ".json")
    cpath = os.path.join(out_dir, stem + ".csv")
    with open(jpath, "w") as f:
        json.dump([asdict(s) for s in segs], f, ensure_ascii=False, indent=1)
    cols = ["序号", "状态", "成片起", "成片止", "成片时长", "原片", "原片起", "原片止", "原片起帧", "原片止帧(含)",
            "原片时长", "速度", "镜像", "相似度", "合并镜头数", "需复核", "切片文件", "备注"]
    with open(cpath, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for i, s in enumerate(segs):
            w.writerow([i + 1, s.status, media.hms(s.q_t0), media.hms(s.q_t1), f"{s.q_t1 - s.q_t0:.3f}",
                        os.path.basename(s.source), media.hms(s.src_t0) if s.source else "",
                        media.hms(s.src_t1) if s.source else "", s.src_f0 if s.source else "",
                        s.src_f1 - 1 if s.source else "", f"{s.src_t1 - s.src_t0:.3f}" if s.source else "",
                        f"{s.speed:.3f}", "是" if s.mirrored else "", f"{s.score:.3f}", s.shots,
                        _review(s), os.path.basename(s.clip) if s.clip else "", s.note])
    return jpath, cpath
