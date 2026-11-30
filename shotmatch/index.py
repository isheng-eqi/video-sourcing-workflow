"""Source library index: sampled frame embeddings for every source video.

Layout of an index directory:
    manifest.json             list of sources with fps/duration and cache file
    emb/<hash>.npz            times (float64) + emb (float16) for one source

A source is re-indexed only when its size/mtime or the index settings change.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from dataclasses import asdict, dataclass

import numpy as np

from . import media
from .embed import INPUT, Embedder

INDEX_VERSION = 3


@dataclass
class IndexSettings:
    fps: float = 4.0
    version: int = INDEX_VERSION


def _key(path: str, st: os.stat_result, s: IndexSettings) -> str:
    raw = f"{os.path.abspath(path)}|{st.st_size}|{int(st.st_mtime)}|{s.fps}|{s.version}"
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


class Index:
    def __init__(self, root: str):
        self.root = root
        self.sources: list[dict] = []
        self.times: np.ndarray = np.zeros(0)
        self.emb: np.ndarray = np.zeros((0, 512), np.float32)
        self.src_id: np.ndarray = np.zeros(0, np.int32)
        self._faiss = None

    # ---------- building ----------
    @staticmethod
    def build(root: str, paths: list[str], settings: IndexSettings | None = None,
              embedder: Embedder | None = None, log=print) -> "Index":
        s = settings or IndexSettings()
        os.makedirs(os.path.join(root, "emb"), exist_ok=True)
        videos = media.list_videos(paths)
        if not videos:
            raise SystemExit("no source videos found")
        emb = embedder
        sources = []
        for i, v in enumerate(videos):
            st = os.stat(v)
            key = _key(v, st, s)
            cache = os.path.join(root, "emb", key + ".npz")
            info = media.probe(v)
            box = media.black_box(media.sample_gray(v, n=40))
            if not os.path.exists(cache):
                emb = emb or Embedder()
                t = time.time()
                w, h = media.scaled_size(info.width, info.height, width=448)
                it = ((ts, media.crop_resize(img, box, INPUT))
                      for ts, img in media.iter_frames(v, sample_fps=s.fps, size=(w, h)))
                ts, e = emb.embed_stream(it)
                np.savez(cache, times=ts, emb=e.astype(np.float16))
                log(f"[index {i + 1}/{len(videos)}] {os.path.basename(v)}: {len(ts)} frames "
                    f"({info.duration:.0f}s) in {time.time() - t:.1f}s")
            else:
                log(f"[index {i + 1}/{len(videos)}] {os.path.basename(v)}: cached")
            sources.append({"path": v, "key": key, "fps": info.fps, "duration": info.duration,
                            "width": info.width, "height": info.height, "has_audio": info.has_audio,
                            "box": list(box)})
        manifest = {"version": INDEX_VERSION, "settings": asdict(s), "sources": sources}
        with open(os.path.join(root, "manifest.json"), "w") as f:
            json.dump(manifest, f, ensure_ascii=False, indent=1)
        return Index.load(root)

    # ---------- loading ----------
    @staticmethod
    def load(root: str) -> "Index":
        with open(os.path.join(root, "manifest.json")) as f:
            m = json.load(f)
        idx = Index(root)
        idx.sources = m["sources"]
        idx.settings = IndexSettings(**m["settings"])
        ts, es, ids = [], [], []
        for i, s in enumerate(idx.sources):
            d = np.load(os.path.join(root, "emb", s["key"] + ".npz"))
            ts.append(d["times"])
            es.append(d["emb"].astype(np.float32))
            ids.append(np.full(len(d["times"]), i, np.int32))
            s["_offset"] = int(sum(len(x) for x in ts[:-1]))
            s["_count"] = len(d["times"])
        idx.times = np.concatenate(ts)
        idx.emb = np.concatenate(es)
        idx.src_id = np.concatenate(ids)
        return idx

    def search(self, q: np.ndarray, k: int) -> tuple[np.ndarray, np.ndarray]:
        """Exact top-k (similarity, global row) for each query embedding.

        Brute-force inner product in blocks; 100 h of source at 4 fps is ~1.4 M
        vectors, which is still fast on a laptop without an ANN library.
        """
        k = min(k, len(self.emb))
        q = np.ascontiguousarray(q, dtype=np.float32)
        best_s = np.full((len(q), k), -np.inf, np.float32)
        best_r = np.zeros((len(q), k), np.int64)
        block = 262144
        for b0 in range(0, len(self.emb), block):
            s = q @ self.emb[b0:b0 + block].T
            kk = min(k, s.shape[1])
            part = np.argpartition(-s, kk - 1, axis=1)[:, :kk]
            ps = np.take_along_axis(s, part, axis=1)
            cs = np.concatenate([best_s, ps], axis=1)
            cr = np.concatenate([best_r, part + b0], axis=1)
            o = np.argsort(-cs, axis=1)[:, :k]
            best_s, best_r = np.take_along_axis(cs, o, axis=1), np.take_along_axis(cr, o, axis=1)
        return best_s, best_r

    def source_rows(self, sid: int) -> slice:
        s = self.sources[sid]
        return slice(s["_offset"], s["_offset"] + s["_count"])


def main_log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)
