"""Command line entry point.

    shotmatch index  <source dirs/files...> --index IDX
    shotmatch match  <query videos/dirs...> --index IDX --out OUT [--cut]
    shotmatch run    --sources SRC... --queries Q... --out OUT      (index + match + cut)
"""
from __future__ import annotations

import argparse
import os
import sys
import time

from . import media
from .embed import Embedder
from .index import Index, IndexSettings
from .match import MatchParams, match_video
from .output import clip_name, cut_clip, merge_shots, write_tables


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def cmd_index(a, emb=None) -> Index:
    return Index.build(a.index, a.sources, IndexSettings(fps=a.index_fps), embedder=emb, log=log)


def cmd_match(a, index: Index | None = None, emb: Embedder | None = None) -> int:
    index = index or Index.load(a.index)
    emb = emb or Embedder(device=a.device)
    p = MatchParams(accept=a.accept, try_mirror=not a.no_mirror)
    queries = media.list_videos(a.queries)
    os.makedirs(a.out, exist_ok=True)
    summary = []
    for qi, qpath in enumerate(queries):
        t = time.time()
        shots, q = match_video(qpath, index, emb, p)
        segs = merge_shots(shots, q, index, p)
        stem = os.path.splitext(os.path.basename(qpath))[0]
        qdir = os.path.join(a.out, stem)
        if a.cut:
            os.makedirs(os.path.join(qdir, "clips"), exist_ok=True)
            for i, s in enumerate(segs):
                if s.status != "matched" and not a.cut_low:
                    continue
                if not s.source or (s.src_f1 - s.src_f0) < a.min_frames:
                    continue
                path = os.path.join(qdir, "clips", clip_name(s, i))
                cut_clip(s, path, crf=a.crf, audio=not a.no_audio)
                s.clip = path
        jpath, cpath = write_tables(segs, qdir, "segments")
        ok = sum(1 for s in segs if s.status == "matched")
        cov = sum(s.q_t1 - s.q_t0 for s in segs if s.status == "matched") / max(1e-6, q.info.duration)
        log(f"[match {qi + 1}/{len(queries)}] {os.path.basename(qpath)}: {len(segs)} segments, "
            f"{ok} matched, {cov:.0%} of duration, {time.time() - t:.1f}s -> {cpath}")
        summary.append((qpath, len(segs), ok, cov))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="shotmatch", description="成片镜头反查原片时间点并按帧切出")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--index", default="shotmatch_index", help="索引目录（默认 ./shotmatch_index）")
        p.add_argument("--device", default="auto", help="auto/mps/cuda/cpu")
        p.add_argument("--index-fps", type=float, default=4.0, help="原片索引采样帧率（默认 4）")

    def matching(p):
        p.add_argument("--out", required=True, help="输出目录")
        p.add_argument("--cut", action="store_true", help="按帧精确切出片段")
        p.add_argument("--cut-low", action="store_true", help="低置信度片段也切出")
        p.add_argument("--accept", type=float, default=0.5, help="接受匹配的相似度阈值（默认 0.5）")
        p.add_argument("--no-mirror", action="store_true", help="不尝试镜像匹配")
        p.add_argument("--no-audio", action="store_true", help="切片不带音频")
        p.add_argument("--crf", type=int, default=16, help="x264 CRF（默认 16）")
        p.add_argument("--min-frames", type=int, default=1, help="短于该帧数的片段不切")

    p = sub.add_parser("index", help="给原片建索引")
    p.add_argument("sources", nargs="+")
    common(p)
    p = sub.add_parser("match", help="反查成片里的镜头")
    p.add_argument("queries", nargs="+")
    common(p)
    matching(p)
    p = sub.add_parser("run", help="建索引 + 反查 + 切片")
    p.add_argument("--sources", nargs="+", required=True)
    p.add_argument("--queries", nargs="+", required=True)
    common(p)
    matching(p)
    a = ap.parse_args(argv)
    if a.cmd == "index":
        cmd_index(a)
        return 0
    if a.cmd == "match":
        return cmd_match(a)
    emb = Embedder(device=a.device)
    idx = cmd_index(a, emb)
    a.cut = True if not a.cut else a.cut
    return cmd_match(a, idx, emb)


if __name__ == "__main__":
    sys.exit(main())
