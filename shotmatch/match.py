"""Locate every shot of an edited query video inside the indexed source library.

Pipeline
  1. Pass 1 over the query: tiny frames for cut detection and small thumbnails
     for geometry. A global "sharp band" removes blurred fill (vertical
     reposts); a per-shot black-bar test removes letterboxing.
  2. Pass 2: every frame is cropped to its shot's content box and embedded
     with SSCD; sampled frames are also embedded mirrored.
  3. Coarse search per shot: k-NN in the index, then a line fit
     t_src = speed * t_query + offset per source (RANSAC for speed).
  4. Embedding alignment: the matched source window is decoded at full frame
     rate; per-frame best matches give a frame-level speed/offset fit that
     prefers common speeds (1.0, 0.5, 2.0, 25/24, ...).
  5. Pixel refinement: SIFT similarity transform between query and source,
     then normalised cross-correlation of thumbnails picks the exact frame.
  6. Shots that only match in part are split; unmatched shots try the lines
     of their neighbours; contiguous pieces are merged later (output.py).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import cv2
import numpy as np

from . import media
from .embed import INPUT, Embedder
from .index import Index

NICE_SPEEDS = np.array(sorted({0.25, 1 / 3, 0.4, 0.5, 0.6, 2 / 3, 0.75, 0.8, 0.9, 1 / 1.001, 1.0, 1.001,
                               24 / 25, 25 / 24, 1.1, 1.2, 1.25, 4 / 3, 1.5, 1.75, 2.0, 2.5, 3.0, 4.0}))
THUMB = 96
SIFT_SIZE = 256


@dataclass
class MatchParams:
    query_fps: float = 8.0        # sampled frames per second for coarse search
    k: int = 24                   # neighbours per query frame
    inlier_tol: float = 0.4       # seconds, coarse line-fit tolerance
    min_sim: float = 0.35         # neighbours below this are ignored
    accept: float = 0.5           # mean similarity needed to accept a shot on its own
    accept_neighbor: float = 0.42 # lower bar when continuing a neighbour's line
    min_speed: float = 0.2
    max_speed: float = 5.0
    cut_threshold: float = 3.0    # adaptive cut-detector ratio
    min_shot: int = 3             # frames
    merge_gap: float = 1.5        # source frames allowed between merged pieces
    max_bridge: int = 24          # query frames: short piece between two pieces on one line adopts it
    try_mirror: bool = True
    refine_search: float = 1.0    # seconds of slack around the coarse line
    max_refine_frames: int = 240
    max_candidates: int = 6
    min_pixel: float = 0.3        # thumbnail NCC needed to accept (when pixel refinement ran)
    pixel_accept: float = 0.85    # ...or accept a weaker embedding when pixels align this well
    pixel_accept_emb: float = 0.42
    pixel_search: float = 24.0    # frames scanned by the coarse pixel pass
    rewarp: bool = False          # tried in v9: fixed 1 of 8 crop+pan shots, broke 2 (evidence is tied)
    rewarp_search: float = 72.0   # frames scanned by the rewarp pass
    flag_ambiguity: bool = True   # mark cropped shots whose offset is not identifiable (crop + pan)
    ambiguity_search: float = 48.0
    ambiguity_frames: int = 8     # flag when equally good offsets span at least this many frames
    trust_pixel: float = 0.6      # below this NCC the pixel offset is ignored (warp unreliable)
    propagate_margin: float = 0.03
    short_piece: int = 16          # query frames; such a piece may adopt a much longer neighbour's line
    short_piece_margin: float = 0.05
    speed_alternatives: int = 4
    sharp_speed: bool = True        # v10: seed2 recall 0.867->0.892; re-pick speed with the 128 px sharp score, pivoting on the shot middle
    sharp_speed_margin: float = 0.03
    sharp_speed_pivot: float = 24.0  # source frames searched around the middle for each speed
    endpoint_refine: bool = False   # tried in v7: hurt accuracy (single-frame ends are ambiguous)
    trajectory_refine: bool = False  # tried in v7: per-frame pixel peaks; net loss on seed 1
    pixel_refine: bool = True
    split: bool = True


@dataclass
class Shot:
    q_start: int                  # first query frame (inclusive)
    q_end: int                    # last query frame (exclusive)
    q_t0: float = 0.0
    q_t1: float = 0.0
    source: Optional[int] = None
    speed: float = 1.0
    offset: float = 0.0           # t_src = speed * t_query + offset
    coarse_score: float = 0.0
    score: float = 0.0            # mean SSCD similarity along the line
    pixel: float = 0.0            # mean thumbnail NCC after refinement
    mirrored: bool = False
    src_t0: float = 0.0
    src_t1: float = 0.0
    src_f0: int = 0
    src_f1: int = 0               # exclusive
    status: str = "unmatched"
    note: str = ""
    ambiguity: int = 0            # source frames of offset ambiguity (crop + pan), 0 = none


@dataclass
class QueryData:
    path: str
    info: media.VideoInfo
    times: np.ndarray             # every frame
    cut_score: np.ndarray
    cuts: list                    # shot start frames + [n]
    band: tuple                   # global content band (fractions)
    boxes: list                   # content box per pass-1 shot
    shot_of: np.ndarray           # pass-1 shot id per frame
    emb: np.ndarray               # (n, 512) every frame
    sampled: np.ndarray           # bool (n,)
    frow: np.ndarray              # row in femb per frame, -1 if not embedded mirrored
    femb: np.ndarray              # mirrored embeddings of sampled frames
    thumbs: np.ndarray            # (n, THUMB, THUMB) gray crops
    sift: dict = None             # frame -> (256, 256) gray crop for SIFT, sampled frames only

    def box_of(self, f: int) -> tuple:
        return self.boxes[int(self.shot_of[f])]


# ---------------------------------------------------------------- geometry

def _longest_true_run(mask: np.ndarray) -> tuple[int, int]:
    best, cur, start = (0, len(mask)), 0, 0
    blen = 0
    for i, m in enumerate(mask):
        if m:
            if cur == 0:
                start = i
            cur += 1
            if cur > blen:
                blen, best = cur, (start, i + 1)
        else:
            cur = 0
    return best


def sharp_band(lap_rows: np.ndarray, lap_cols: np.ndarray, ratio: float = 0.25) -> tuple:
    """Detect a sharp foreground band inside blurred fill.

    lap_rows / lap_cols: mean |Laplacian| profile along y / x (averaged over frames).
    Blurred fill has near-zero detail except where overlays (watermarks, titles)
    sit on it; overlays are short runs, so we take the longest run of detailed
    rows rather than the outermost ones.
    """
    out = []
    for prof in (lap_rows, lap_cols):
        n = len(prof)
        sm = np.convolve(prof, np.ones(9) / 9, mode="same")
        ref = np.percentile(sm, 90)
        if ref <= 1e-3:
            out.append((0.0, 1.0))
            continue
        a, b = _longest_true_run(sm >= ratio * ref)
        if (b - a) / n > 0.9 or (b - a) / n < 0.2:
            out.append((0.0, 1.0))
        else:
            out.append((a / n, b / n))
    (y0, y1), (x0, x1) = out
    return (x0, y0, x1, y1)


def shot_black_box(gray: np.ndarray, band: tuple) -> tuple:
    """Black-bar box inside `band` for the frames of one shot (gray: (k, h, w))."""
    h, w = gray.shape[1:]
    bx0, by0, bx1, by1 = int(band[0] * w), int(band[1] * h), int(round(band[2] * w)), int(round(band[3] * h))
    sub = gray[:, by0:by1, bx0:bx1]
    bb = media.black_box(sub, thr=20.0, frac=0.9)
    bw, bh = band[2] - band[0], band[3] - band[1]
    return (band[0] + bb[0] * bw, band[1] + bb[1] * bh, band[0] + bb[2] * bw, band[1] + bb[3] * bh)


# ---------------------------------------------------------------- cuts

def cut_scores(tiny: np.ndarray, hists: np.ndarray) -> np.ndarray:
    """Per-frame dissimilarity to the previous frame (0 for frame 0)."""
    n = len(tiny)
    d = np.zeros(n)
    if n < 2:
        return d
    g = tiny.astype(np.float32)
    pix = np.abs(g[1:] - g[:-1]).mean(axis=(1, 2)) / 255.0
    hd = 0.5 * np.abs(hists[1:] - hists[:-1]).sum(axis=1)
    d[1:] = (pix * 2.0 + hd) / 2.0
    return d


def detect_cuts(score: np.ndarray, threshold: float, min_shot: int, win: int = 8) -> list[int]:
    """Frame indices that start a new shot (always includes 0)."""
    n = len(score)
    cuts = [0]
    for i in range(1, n):
        lo, hi = max(1, i - win), min(n, i + win + 1)
        nb = np.concatenate([score[lo:i], score[i + 1:hi]])
        base = np.median(nb) if len(nb) else 0.0
        s = score[i]
        if s > 0.1 and s > threshold * (base + 0.01):
            if i - cuts[-1] >= min_shot:
                cuts.append(i)
            elif len(cuts) > 1 and s > score[cuts[-1]]:
                # v11 tried keeping the first of two strong spikes: fixed 1 cut, broke 4
                cuts[-1] = i
    return cuts


def _hist(rgb_small: np.ndarray) -> np.ndarray:
    hsv = cv2.cvtColor(rgb_small, cv2.COLOR_RGB2HSV)
    h = cv2.calcHist([hsv], [0, 1], None, [16, 8], [0, 180, 0, 256]).ravel()
    return h / max(h.sum(), 1)


# ---------------------------------------------------------------- query loading

def _suspicious_box(box: tuple, band: tuple) -> bool:
    """Bars on both axes at once, or most of the picture removed: a dark scene, not a letterbox."""
    bw, bh = band[2] - band[0], band[3] - band[1]
    mx = ((box[0] - band[0]) + (band[2] - box[2])) / max(bw, 1e-6)
    my = ((box[1] - band[1]) + (band[3] - box[3])) / max(bh, 1e-6)
    area = (box[2] - box[0]) * (box[3] - box[1]) / max(bw * bh, 1e-6)
    return (mx > 0.04 and my > 0.04) or area < 0.5


def _sanitize_boxes(boxes: list, band: tuple) -> list:
    """Replace suspicious per-shot boxes with the nearest sane neighbour's box (or the band)."""
    ok = [not _suspicious_box(b, band) for b in boxes]
    out = list(boxes)
    for k, b in enumerate(boxes):
        if ok[k]:
            continue
        repl = tuple(band)
        for d in range(1, len(boxes)):
            cands = [j for j in (k - d, k + d) if 0 <= j < len(boxes) and ok[j]]
            if cands:
                repl = boxes[cands[0]]
                break
        out[k] = repl
    return out


def _work_size(info: media.VideoInfo) -> tuple[int, int]:
    return media.scaled_size(info.width, info.height, short_side=360)


def load_query(path: str, emb: Embedder, p: MatchParams) -> QueryData:
    info = media.probe(path)
    W, H = _work_size(info)
    # ---- pass 1: geometry + cuts on small frames
    times, tiny, hists, small, lap_r, lap_c = [], [], [], [], None, None
    gw, gh = media.scaled_size(info.width, info.height, width=160)
    for t, img in media.iter_frames(path, size=(gw, gh)):
        times.append(t)
        g = cv2.cvtColor(img, cv2.COLOR_RGB2GRAY)
        small.append(g)
        tiny.append(cv2.resize(g, (64, 36), interpolation=cv2.INTER_AREA))
        hists.append(_hist(cv2.resize(img, (32, 32), interpolation=cv2.INTER_AREA)))
        lap = np.abs(cv2.Laplacian(g.astype(np.float32), cv2.CV_32F, ksize=3))
        lap_r = lap.mean(axis=1) if lap_r is None else lap_r + lap.mean(axis=1)
        lap_c = lap.mean(axis=0) if lap_c is None else lap_c + lap.mean(axis=0)
    if not times:
        raise RuntimeError(f"no frames decoded from {path}")
    n = len(times)
    times = np.asarray(times)
    small = np.stack(small)
    cut = cut_scores(np.stack(tiny), np.stack(hists))
    cuts = detect_cuts(cut, p.cut_threshold, p.min_shot) + [n]
    band = sharp_band(lap_r / n, lap_c / n)
    boxes, shot_of = [], np.zeros(n, np.int32)
    for k, (a, b) in enumerate(zip(cuts[:-1], cuts[1:])):
        sel = np.linspace(a, b - 1, min(b - a, 12)).round().astype(int)
        boxes.append(shot_black_box(small[sel], band))
        shot_of[a:b] = k
    boxes = _sanitize_boxes(boxes, band)
    # ---- pass 2: embeddings of every frame, mirrored embeddings of sampled frames
    step = max(1, int(round(info.fps / p.query_fps)))
    sampled = np.zeros(n, bool)
    for a, b in zip(cuts[:-1], cuts[1:]):
        sampled[a:b:step] = True
        sampled[b - 1] = True
    crops, fcrops, thumbs, embs, fembs = [], [], [], [], []
    frow = np.full(n, -1, np.int64)
    sift: dict = {}
    i = 0
    for _t, img in media.iter_frames(path, size=(W, H)):
        if i >= n:
            break
        c = media.crop_resize(img, boxes[shot_of[i]], INPUT)
        crops.append(c)
        thumbs.append(cv2.cvtColor(cv2.resize(c, (THUMB, THUMB), interpolation=cv2.INTER_AREA), cv2.COLOR_RGB2GRAY))
        if sampled[i]:
            sift[i] = cv2.cvtColor(media.crop_resize(img, boxes[shot_of[i]], SIFT_SIZE), cv2.COLOR_RGB2GRAY)
        if p.try_mirror and sampled[i]:
            frow[i] = len(fcrops) + sum(len(x) for x in fembs)
            fcrops.append(np.ascontiguousarray(c[:, ::-1]))
        if len(crops) >= 512:
            embs.append(emb.embed_array(np.stack(crops)))
            crops = []
        if len(fcrops) >= 512:
            fembs.append(emb.embed_array(np.stack(fcrops)))
            fcrops = []
        i += 1
    if crops:
        embs.append(emb.embed_array(np.stack(crops)))
    if fcrops:
        fembs.append(emb.embed_array(np.stack(fcrops)))
    e = np.concatenate(embs)
    if len(e) < n:  # decoder returned fewer frames on the second pass
        n = len(e)
        times, cut, sampled, frow, shot_of = times[:n], cut[:n], sampled[:n], frow[:n], shot_of[:n]
        cuts = [c for c in cuts if c < n] + [n]
    femb = np.concatenate(fembs) if fembs else np.zeros((0, e.shape[1]), np.float32)
    return QueryData(path, info, times, cut, cuts, band, boxes, shot_of, e, sampled, frow, femb, np.stack(thumbs)[:n], sift)


# ---------------------------------------------------------------- coarse search

@dataclass
class Line:
    source: int
    speed: float
    offset: float
    score: float      # sum over query frames of best supporting similarity
    support: float    # fraction of query frames supporting the line
    mirrored: bool = False


def _line_score(tq, ts, sim, qi, nq, a, b, tol):
    ok = np.abs(ts - (a * tq + b)) <= tol
    best = np.zeros(nq)
    np.maximum.at(best, qi[ok], sim[ok])
    return best.sum(), (best > 0).mean()


def fit_lines(tq, ts, sim, qi, nq, sid, p: MatchParams, rng) -> list[Line]:
    out: list[Line] = []
    tol = p.inlier_tol
    off = ts - tq
    bins = np.round(off / 0.25).astype(np.int64)
    uniq, inv = np.unique(bins, return_inverse=True)
    w = np.zeros(len(uniq))
    np.add.at(w, inv, sim)
    for j in np.argsort(-w)[:3]:
        b0 = float(np.median(off[inv == j]))
        sc, sup = _line_score(tq, ts, sim, qi, nq, 1.0, b0, tol)
        out.append(Line(sid, 1.0, b0, sc, sup))
    if len(np.unique(qi)) >= 4 and tq.max() - tq.min() >= 0.75:
        n = len(tq)
        iters = min(300, n * 2)
        i1, i2 = rng.integers(0, n, iters), rng.integers(0, n, iters)
        dt = tq[i2] - tq[i1]
        good = np.abs(dt) > 0.3
        a = np.where(good, (ts[i2] - ts[i1]) / np.where(good, dt, 1), 0)
        good &= (a >= p.min_speed) & (a <= p.max_speed)
        best = None
        for k in np.nonzero(good)[0]:
            ak = a[k]
            bk = ts[i1[k]] - ak * tq[i1[k]]
            sc, sup = _line_score(tq, ts, sim, qi, nq, ak, bk, tol)
            if best is None or sc > best[0]:
                best = (sc, sup, ak, bk)
        if best is not None:
            sc, sup, ak, bk = best
            ok = np.abs(ts - (ak * tq + bk)) <= tol
            if ok.sum() >= 3 and np.ptp(tq[ok]) > 0.3:
                A = np.vstack([tq[ok], np.ones(ok.sum())]).T
                ak2, bk2 = np.linalg.lstsq(A, ts[ok], rcond=None)[0]
                if p.min_speed <= ak2 <= p.max_speed:
                    sc2, sup2 = _line_score(tq, ts, sim, qi, nq, ak2, bk2, tol)
                    if sc2 >= sc:
                        sc, sup, ak, bk = sc2, sup2, ak2, bk2
            out.append(Line(sid, float(ak), float(bk), sc, sup))
    return out


def coarse_candidates(index: Index, q_t: np.ndarray, q_emb: np.ndarray, p: MatchParams,
                      top: int = 4, rng=None, mirrored: bool = False) -> list[Line]:
    rng = rng or np.random.default_rng(0)
    nq = len(q_t)
    if nq == 0:
        return []
    sims, rows = index.search(q_emb, p.k)
    qi = np.repeat(np.arange(nq), sims.shape[1])
    sims, rows = sims.ravel(), rows.ravel()
    keep = sims >= p.min_sim
    qi, sims, rows = qi[keep], sims[keep], rows[keep]
    if len(rows) == 0:
        return []
    sid, ts, tq = index.src_id[rows], index.times[rows], q_t[qi]
    lines: list[Line] = []
    for s in np.unique(sid):
        m = sid == s
        lines += fit_lines(tq[m], ts[m], sims[m], qi[m], nq, int(s), p, rng)
    lines.sort(key=lambda l: -(l.score * (1.0 if abs(l.speed - 1) < 1e-6 else 0.97)))
    uniq: list[Line] = []
    for l in lines:
        if any(u.source == l.source and abs(u.speed - l.speed) < 0.05 and abs(u.offset - l.offset) < 1.0
               for u in uniq):
            continue
        l.score /= nq
        l.mirrored = mirrored
        uniq.append(l)
        if len(uniq) >= top:
            break
    return uniq


# ---------------------------------------------------------------- source windows

class SourceWindows:
    """Full-frame-rate source embeddings + gray crops, cached in aligned chunks.

    Windows requested by different shots overlap heavily (candidate lines,
    propagation), so every CHUNK-second block of a source is decoded and
    embedded at most once per query run.
    """

    CHUNK = 2.0

    def __init__(self, index: Index, emb: Embedder, max_chunks: int = 400):
        self.index, self.emb, self.max_chunks = index, emb, max_chunks
        self.chunks: dict = {}  # (sid, k) -> (times, emb, gray)

    def _decode(self, sid: int, k0: int, k1: int) -> None:
        s = self.index.sources[sid]
        w, h = media.scaled_size(s["width"], s["height"], width=448)
        box = tuple(s.get("box", (0, 0, 1, 1)))
        t0, t1 = k0 * self.CHUNK, (k1 + 1) * self.CHUNK
        ts, crops, grays = [], [], []
        for t, img in media.iter_frames(s["path"], start=t0, end=t1, size=(w, h)):
            ts.append(t)
            crops.append(media.crop_resize(img, box, INPUT))
            grays.append(cv2.cvtColor(media.crop_resize(img, box, SIFT_SIZE), cv2.COLOR_RGB2GRAY))
        ts = np.asarray(ts)
        e = self.emb.embed_array(np.stack(crops)) if crops else np.zeros((0, 512), np.float32)
        g = np.stack(grays) if grays else np.zeros((0, SIFT_SIZE, SIFT_SIZE), np.uint8)
        for k in range(k0, k1 + 1):
            m = (ts >= k * self.CHUNK - 1e-6) & (ts < (k + 1) * self.CHUNK - 1e-6)
            self.chunks[(sid, k)] = (ts[m], e[m], g[m])
        while len(self.chunks) > self.max_chunks:
            self.chunks.pop(next(iter(self.chunks)))

    def get(self, sid: int, t0: float, t1: float):
        s = self.index.sources[sid]
        t0, t1 = max(0.0, t0), min(s["duration"] + 0.5, t1)
        if t1 <= t0:
            return np.zeros(0), np.zeros((0, 512), np.float32), np.zeros((0, SIFT_SIZE, SIFT_SIZE), np.uint8)
        k0, k1 = int(t0 // self.CHUNK), int(t1 // self.CHUNK)
        k = k0
        while k <= k1:  # decode each run of missing chunks in one pass
            if (sid, k) in self.chunks:
                k += 1
                continue
            j = k
            while j + 1 <= k1 and (sid, j + 1) not in self.chunks:
                j += 1
            self._decode(sid, k, j)
            k = j + 1
        parts = [self.chunks[(sid, k)] for k in range(k0, k1 + 1)]
        ts = np.concatenate([x[0] for x in parts])
        e = np.concatenate([x[1] for x in parts])
        g = np.concatenate([x[2] for x in parts])
        m = (ts >= t0) & (ts < t1)
        return ts[m], e[m], g[m]


def _nearest_idx(sorted_t: np.ndarray, t: np.ndarray) -> np.ndarray:
    if len(sorted_t) == 1:
        return np.zeros(len(t), np.int64)
    i = np.clip(np.searchsorted(sorted_t, t), 1, len(sorted_t) - 1)
    return np.where(np.abs(t - sorted_t[i - 1]) <= np.abs(sorted_t[i] - t), i - 1, i)


SIMPLE_SPEEDS = [1.0, 0.5, 2.0, 1.5, 0.75, 1.25, 0.25, 3.0, 4.0, 1 / 3, 2 / 3, 4 / 3, 0.8, 1.2, 0.6, 0.4,
                 2.5, 1.75, 25 / 24, 24 / 25, 0.9, 1.1]


def _simple_speed(a: float, rel: float = 0.03) -> Optional[float]:
    """First (simplest) common speed within rel of a, or None."""
    for x in SIMPLE_SPEEDS:
        if abs(a - x) <= rel * x:
            return x
    return None


def _snap_speed(a: float, rel: float = 0.006) -> float:
    j = int(np.argmin(np.abs(NICE_SPEEDS - a)))
    return float(NICE_SPEEDS[j]) if abs(NICE_SPEEDS[j] - a) <= rel * a else a


# ---------------------------------------------------------------- embedding alignment

def _score_line(S, tq, st, a, b, fps_s):
    ts = a * tq + b
    inside = (ts >= st[0] - 0.5 / fps_s) & (ts <= st[-1] + 0.5 / fps_s)
    if inside.mean() < 0.8:
        return -1.0, None
    j = _nearest_idx(st, ts)
    v = S[np.arange(len(tq)), j]
    return float(v[inside].mean()), v


def embed_align(tq, eq, line: Line, st, se, rng):
    """Frame-level (speed, offset) from embeddings. Returns (score, speed, offset, per-frame sims)."""
    if len(st) < 2:
        return -1.0, line.speed, line.offset, None, []
    S = eq @ se.T
    fps_s = 1.0 / max(1e-3, float(np.median(np.diff(st))))
    speeds = {1.0, line.speed, _snap_speed(line.speed, 0.08)}
    # per-frame argmax -> robust line fit
    if len(tq) >= 6 and tq[-1] - tq[0] > 0.6:
        j = S.argmax(axis=1)
        conf = S.max(axis=1)
        xs, ys = tq, st[j]
        best = None
        for _ in range(150):
            i1, i2 = rng.integers(0, len(xs), 2)
            if abs(xs[i2] - xs[i1]) < 0.3:
                continue
            a = (ys[i2] - ys[i1]) / (xs[i2] - xs[i1])
            if not (0.2 <= a <= 5):
                continue
            b = ys[i1] - a * xs[i1]
            ok = np.abs(ys - (a * xs + b)) <= 1.5 / fps_s
            sc = conf[ok].sum()
            if best is None or sc > best[0]:
                best = (sc, ok)
        if best is not None and best[1].sum() >= 4:
            ok = best[1]
            a = float(np.polyfit(xs[ok], ys[ok], 1)[0])
            if 0.2 <= a <= 5:
                speeds |= {a, _snap_speed(a)}
    if tq[-1] - tq[0] > 0.25:
        speeds |= set(NICE_SPEEDS.tolist())
    tc = 0.5 * (tq[0] + tq[-1])
    centre = line.speed * tc + line.offset
    span = 1.0 + 0.08 * (tq[-1] - tq[0])
    res = []
    for a in sorted(speeds):
        b0 = centre - a * tc
        for d in np.arange(-span, span + 1e-9, 0.5 / fps_s):
            sc, _v = _score_line(S, tq, st, a, b0 + d, fps_s)
            if sc > -1:
                res.append((sc, a, b0 + d))
    if not res:
        return -1.0, line.speed, line.offset, None, []
    per_speed: dict = {}
    for r in res:
        if r[1] not in per_speed or r[0] > per_speed[r[1]][0]:
            per_speed[r[1]] = r
    alts = sorted(per_speed.values(), key=lambda r: -r[0])
    top = max(r[0] for r in res)
    # Occam: speed 1 if it is within a hair of the best; else a common speed; else the raw best
    tol = 0.01
    one = [r for r in res if abs(r[1] - 1.0) < 1e-9 and r[0] >= top - tol]
    nice = [r for r in res if any(abs(r[1] - x) < 1e-9 for x in NICE_SPEEDS) and r[0] >= top - tol]
    sc, a, b = max(one or nice or res, key=lambda r: r[0])
    _sc, v = _score_line(S, tq, st, a, b, fps_s)
    return sc, a, b, v, alts


# ---------------------------------------------------------------- pixel refinement

_SIFT = None


def _sift():
    global _SIFT
    if _SIFT is None:
        _SIFT = cv2.SIFT_create(nfeatures=800)
    return _SIFT


def estimate_warp(qimg: np.ndarray, simg: np.ndarray) -> Optional[np.ndarray]:
    """2x3 affine mapping source crop coords -> query crop coords (both SIFT_SIZE)."""
    s = _sift()
    kq, dq = s.detectAndCompute(qimg, None)
    ks, ds = s.detectAndCompute(simg, None)
    if dq is None or ds is None or len(kq) < 8 or len(ks) < 8:
        return None
    m = cv2.BFMatcher(cv2.NORM_L2).knnMatch(ds, dq, k=2)
    good = [a for a, b in (x for x in m if len(x) == 2) if a.distance < 0.75 * b.distance]
    if len(good) < 8:
        return None
    ps = np.float32([ks[g.queryIdx].pt for g in good])
    pq = np.float32([kq[g.trainIdx].pt for g in good])
    M, inl = cv2.estimateAffine2D(ps, pq, method=cv2.RANSAC, ransacReprojThreshold=4.0)
    if M is None or inl is None or inl.sum() < 8:
        return None
    sx, sy = np.hypot(M[0, 0], M[1, 0]), np.hypot(M[0, 1], M[1, 1])
    if not (0.3 < sx < 4 and 0.3 < sy < 4) or abs(M[0, 1]) > 0.3 * sx or abs(M[1, 0]) > 0.3 * sy:
        return None
    return M


def _ncc(a: np.ndarray, b: np.ndarray, mask: np.ndarray) -> float:
    a, b = a[mask], b[mask]
    a = a - a.mean()
    b = b - b.mean()
    d = np.sqrt((a * a).sum() * (b * b).sum())
    return float((a * b).sum() / d) if d > 1e-6 else 0.0


def _rewarp_scan(q: QueryData, fr: list, qimgs: dict, a: float, b: float, st: np.ndarray, sg: np.ndarray,
                 fps_s: float, search: float, step: float = 4.0, n_probe: int = 3) -> float:
    """Wide offset search that re-estimates the warp at every candidate offset.

    With one warp fixed at the initial guess, a cropped shot of a panning
    source still scores high at the wrong offset, because a different region
    of the source lines up. Re-estimating the warp at each candidate removes
    that bias; candidates are then compared with the 128 px sharp score on
    three frames spread over the shot. Returns the (possibly moved) offset.
    """
    probe = [fr[i] for i in np.unique(np.linspace(0, len(fr) - 1, min(len(fr), n_probe)).round().astype(int))]
    tq = np.array([q.times[f] for f in probe])

    def score(bb):
        js = _nearest_idx(st, a * tq + bb)
        if np.any(np.abs(st[js] - (a * tq + bb)) > 1.0 / fps_s):
            return None
        fm = len(probe) // 2
        M = estimate_warp(qimgs[probe[fm]], sg[int(js[fm])])
        if M is None:
            return None
        v = [_sharp_score(qimgs[f], sg[int(j)], M) for f, j in zip(probe, js)]
        return float(np.mean(v)) if min(v) > -1 else None

    base = score(b)
    if base is None:
        return b
    best_s, best_b = base, b
    for d in np.arange(-search, search + 1e-9, step):
        if abs(d) < 1e-9:
            continue
        s = score(b + d / fps_s)
        if s is not None and s > best_s:
            best_s, best_b = s, b + d / fps_s
    if best_b == b or best_s < base + 0.03:
        return b
    # local polish around the winner with the same rewarped score
    for d in np.arange(-step + 1, step, 1.0):
        s = score(best_b + d / fps_s)
        if s is not None and s > best_s:
            best_s, best_b = s, best_b + d / fps_s
    return best_b


def pixel_refine(q: QueryData, frames: np.ndarray, mirrored: bool, a: float, b: float,
                 st: np.ndarray, sg: np.ndarray, max_frames: int = 20, search: float = 3.0,
                 sharp: bool = True, sharp_min: float = 0.6, rewarp: bool = False):
    """Pick the exact frame offset with thumbnail NCC. Returns (new_b, mean_ncc)."""
    fr = [f for f in frames if f in q.sift]
    if not fr or len(st) < 2:
        return b, 0.0
    fr = [fr[i] for i in np.unique(np.linspace(0, len(fr) - 1, min(len(fr), max_frames)).round().astype(int))]
    fps_s = 1.0 / max(1e-3, float(np.median(np.diff(st))))
    qimgs = {f: (q.sift[f][:, ::-1] if mirrored else q.sift[f]) for f in fr}
    fm = fr[len(fr) // 2]
    jm = int(_nearest_idx(st, np.array([a * q.times[fm] + b]))[0])
    M = estimate_warp(qimgs[fm], sg[jm])
    R = 64
    scale = R / SIFT_SIZE
    if M is None:
        M = np.float32([[1, 0, 0], [0, 1, 0]])
    Ms = M.copy()
    Ms[:, :2] *= 1.0
    Ms = Ms * scale  # maps source 256-px coords to query 64-px coords
    valid = cv2.warpAffine(np.ones((SIFT_SIZE, SIFT_SIZE), np.uint8), Ms, (R, R), flags=cv2.INTER_NEAREST) > 0
    if valid.mean() < 0.3:
        return b, 0.0
    qs = {f: cv2.GaussianBlur(cv2.resize(qimgs[f], (R, R), interpolation=cv2.INTER_AREA).astype(np.float32), (3, 3), 0)
          for f in fr}
    warped: dict = {}

    def wimg(j):
        if j not in warped:
            src = cv2.GaussianBlur(sg[j], (5, 5), 0)
            warped[j] = cv2.GaussianBlur(cv2.warpAffine(src, Ms, (R, R), flags=cv2.INTER_AREA).astype(np.float32), (3, 3), 0)
        return warped[j]

    tqf_all = np.array([q.times[f] for f in fr])

    def scan(centre, lo, hi, step, sel):
        best = (-2.0, centre)
        tqf = tqf_all[sel]
        for d in np.arange(lo, hi + 1e-9, step):
            bb = centre + d / fps_s
            js = _nearest_idx(st, a * tqf + bb)
            if np.any(np.abs(st[js] - (a * tqf + bb)) > 1.0 / fps_s):
                continue
            sc = float(np.mean([_ncc(qs[fr[i]], wimg(int(j)), valid) for i, j in zip(sel, js)]))
            if sc > best[0] + 1e-4 or (abs(sc - best[0]) <= 1e-4 and abs(bb - b) < abs(best[1] - b)):
                best = (sc, bb)
        return best

    allsel = np.arange(len(fr))
    if search > 3:
        # coarse whole-frame scan on a few frames; move only for a clear gain
        few = np.unique(np.linspace(0, len(fr) - 1, min(len(fr), 8)).round().astype(int))
        here = scan(b, 0, 0, 1, few)
        wide = scan(b, -search, search, 1.0, few)
        centre = wide[1] if wide[0] > here[0] + 0.01 else b
        if rewarp:
            centre = _rewarp_scan(q, fr, qimgs, a, centre, st, sg, fps_s, search)
        best = scan(centre, -1.5, 1.5, 0.25, allsel)
    else:
        best = scan(b, -search, search, 0.25, allsel)
    if sharp and best[0] >= sharp_min:
        # final whole-frame decision at 128 px with intensity + gradient NCC:
        # the 64 px score is nearly flat across +-2 frames, this one peaks
        sel = np.unique(np.linspace(0, len(fr) - 1, min(len(fr), 10)).round().astype(int))
        tq_s = tqf_all[sel]
        scores = {}
        for d in (-2, -1, 0, 1, 2):
            bb = best[1] + d / fps_s
            js = _nearest_idx(st, a * tq_s + bb)
            if np.any(np.abs(st[js] - (a * tq_s + bb)) > 1.0 / fps_s):
                continue
            v = [_sharp_score(qimgs[fr[i]], sg[int(j)], M) for i, j in zip(sel, js)]
            if min(v) > -1:
                scores[d] = float(np.mean(v))
        if 0 in scores:
            dbest = max(scores, key=scores.get)
            if dbest != 0 and scores[dbest] > scores[0] + 0.01:
                return best[1] + dbest / fps_s, best[0]
    return best[1], best[0]


# ---------------------------------------------------------------- per-shot solve

def _subsample(n: int, m: int) -> np.ndarray:
    if n <= m:
        return np.arange(n)
    return np.unique(np.linspace(0, n - 1, m).round().astype(int))


def _shot_query(q: QueryData, frames: np.ndarray, mirrored: bool, p: MatchParams):
    if mirrored:
        fs = frames[q.frow[frames] >= 0]
        return fs, q.times[fs], q.femb[q.frow[fs]]
    fs = frames[_subsample(len(frames), p.max_refine_frames)]
    return fs, q.times[fs], q.emb[fs]


def try_line(q: QueryData, frames: np.ndarray, line: Line, win: SourceWindows, p: MatchParams, rng,
             fixed: bool = False):
    """Fit (fixed=False) or just evaluate (fixed=True) a line on a range of query frames."""
    fs, tq, eq = _shot_query(q, frames, line.mirrored, p)
    if len(fs) == 0:
        return None
    slack = p.refine_search + 0.08 * (tq[-1] - tq[0])
    if p.rewarp and not fixed:
        fps_guess = index_fps = win.index.sources[line.source]["fps"]
        slack = max(slack, p.rewarp_search / fps_guess * max(1.0, line.speed) + 0.2)
    t_lo = min(line.speed * tq[0], line.speed * tq[-1]) + line.offset - slack - 0.3
    t_hi = max(line.speed * tq[0], line.speed * tq[-1]) + line.offset + slack + 0.3
    st, se, sg = win.get(line.source, t_lo, t_hi)
    if len(st) < 2:
        return None
    fps_s = 1.0 / max(1e-3, float(np.median(np.diff(st))))
    if fixed:
        a, b = line.speed, line.offset
        sc, _v = _score_line(eq @ se.T, tq, st, a, b, fps_s)
        alts = []
    else:
        sc, a, b, _v, alts = embed_align(tq, eq, line, st, se, rng)
    if sc < 0:
        return None
    pix = 0.0
    if p.pixel_refine and sc >= 0.3:
        b_emb = b
        b, pix = pixel_refine(q, frames, line.mirrored, a, b, st, sg, search=0.5 if fixed else p.pixel_search)
        if p.rewarp and not fixed and pix >= p.trust_pixel:
            fr_all = [f for f in frames if f in q.sift]
            if fr_all:
                qimgs = {f: (q.sift[f][:, ::-1] if line.mirrored else q.sift[f]) for f in fr_all}
                b_rw = _rewarp_scan(q, fr_all, qimgs, a, b, st, sg, fps_s, p.rewarp_search)
                if abs(b_rw - b) * fps_s >= 0.5:
                    b2, pix2 = pixel_refine(q, frames, line.mirrored, a, b_rw, st, sg, search=1.5)
                    if pix2 >= pix - 0.02:
                        b, pix = b2, pix2
        if pix < p.trust_pixel:
            b = b_emb
        # speed arbitration by pixels: embeddings barely separate nearby speeds
        tried = [a]
        for sc2, a2, b2 in alts:
            if len(tried) >= p.speed_alternatives + 1 or sc2 < sc - 0.05:
                break
            # alternatives must be distinct speeds: 1.001 / 24/25 / 25/24 are not
            # real alternatives to 1.0 and would use up all the slots
            if any(abs(a2 - x) <= 0.06 * x for x in tried):
                continue
            tried.append(a2)
            if pix < p.trust_pixel:
                break  # pixels cannot arbitrate speeds here; keep the embedding choice
            b2r, pix2 = pixel_refine(q, frames, line.mirrored, a2, b2, st, sg, search=8.0)
            if pix2 < p.trust_pixel:
                continue
            is1, was1 = abs(a2 - 1.0) < 1e-9, abs(a - 1.0) < 1e-9
            if was1:
                better = pix2 > pix + 0.02
            elif is1:
                better = pix2 > pix - 0.01
            else:
                better = pix2 > pix + 0.01
            if better:
                a, b, pix, sc = a2, b2r, pix2, sc2
        if p.trajectory_refine and pix >= p.trust_pixel and not fixed:
            er = trajectory_refine(q, frames, line.mirrored, a, b, st, sg)
            if er is not None:
                a3, b3, _n = er
                if abs(a3 - a) > 1e-6 or abs(b3 - b) * fps_s >= 0.5:
                    b3r, pix3 = pixel_refine(q, frames, line.mirrored, a3, b3, st, sg, search=1.0)
                    if pix3 >= pix - (0.0 if abs(a3 - a) > 1e-6 else 0.01):
                        S = eq @ se.T
                        sc3, _ = _score_line(S, tq, st, a3, b3r, fps_s)
                        if sc3 >= sc - 0.03:
                            a, b, pix, sc = a3, b3r, pix3, sc3
        if p.sharp_speed and not fixed and pix >= p.trust_pixel:
            r = sharp_speed(q, frames, line.mirrored, a, b, st, sg, p)
            if r is not None:
                a, b = r
                b, pix = pixel_refine(q, frames, line.mirrored, a, b, st, sg, search=1.5)
        sc2, _ = _score_line(eq @ se.T, tq, st, a, b, 1.0 / max(1e-3, float(np.median(np.diff(st)))))
        sc = max(sc2, -1.0) if sc2 > -1 else sc
    return dict(score=sc, speed=a, offset=b, pixel=pix, line=line)


def _quality(r: dict, p: MatchParams) -> float:
    return r["score"] + (0.5 * r["pixel"] if p.pixel_refine else 0.0)


def _accepted(sc: float, pix: float, thr: float, p: MatchParams) -> bool:
    if p.pixel_refine and sc >= p.pixel_accept_emb and pix >= p.pixel_accept:
        # heavy edits (vertical + noise + captions) push SSCD down to ~0.45, but a
        # geometric warp that lines the pixels up this well does not happen by chance
        return True
    return sc >= thr and (not p.pixel_refine or pix >= p.min_pixel)


def solve_shot(q: QueryData, a: int, b: int, index: Index, win: SourceWindows, p: MatchParams, rng) -> Shot:
    sh = Shot(a, b, float(q.times[a]), float(q.times[b - 1]))
    frames = np.arange(a, b)
    samp = frames[q.sampled[a:b]]
    if len(samp) < 3:
        samp = frames[_subsample(len(frames), 3)]
    cands = coarse_candidates(index, q.times[samp], q.emb[samp], p, rng=rng)
    if p.try_mirror:
        fs = samp[q.frow[samp] >= 0]
        if len(fs):
            cands += coarse_candidates(index, q.times[fs], q.femb[q.frow[fs]], p, top=2, rng=rng, mirrored=True)
    cands.sort(key=lambda l: -l.score)
    best = None
    for line in cands[: p.max_candidates]:
        r = try_line(q, frames, line, win, p, rng)
        if r and (best is None or _quality(r, p) > _quality(best, p)):
            best = r
        if best and best["score"] > 0.85 and (best["pixel"] > 0.8 or not p.pixel_refine):
            break
    if best:
        _apply(sh, best, q, index, p)
    return sh


def _apply(sh: Shot, r: dict, q: QueryData, index: Index, p: MatchParams, neighbour: bool = False) -> None:
    line = r["line"]
    sh.source, sh.speed, sh.offset, sh.mirrored = line.source, r["speed"], r["offset"], line.mirrored
    sh.coarse_score, sh.score, sh.pixel = line.score, r["score"], r["pixel"]
    src = index.sources[line.source]
    stimes = media.frame_times(src["path"])
    f0 = media.nearest_frame(stimes, sh.speed * q.times[sh.q_start] + sh.offset)
    fl = media.nearest_frame(stimes, sh.speed * q.times[sh.q_end - 1] + sh.offset)
    sh.src_f0, sh.src_f1 = min(f0, fl), max(f0, fl) + 1
    sh.src_t0 = float(stimes[sh.src_f0])
    sh.src_t1 = float(stimes[sh.src_f1]) if sh.src_f1 < len(stimes) else float(stimes[-1] + 1 / src["fps"])
    thr = p.accept_neighbor if neighbour else p.accept
    sh.status = "matched" if _accepted(sh.score, sh.pixel, thr, p) else ("low" if sh.score >= 0.3 else "unmatched")
    if neighbour:
        sh.note = "neighbour"


def match_video(path: str, index: Index, emb: Embedder, p: MatchParams | None = None,
                log=None) -> tuple[list[Shot], QueryData]:
    p = p or MatchParams()
    q = load_query(path, emb, p)
    win = SourceWindows(index, emb)
    rng = np.random.default_rng(0)
    shots = [solve_shot(q, a, b, index, win, p, rng) for a, b in zip(q.cuts[:-1], q.cuts[1:])]
    _propagate(shots, q, index, win, p, rng)
    if p.flag_ambiguity:
        for sh in shots:
            if sh.status == "matched":
                w = offset_ambiguity(q, sh, win, p)
                if w >= p.ambiguity_frames:
                    sh.ambiguity = w
                    sh.note = (sh.note + f" 裁切+摇镜：起点可能偏差±{w}帧，请人工确认").strip()
    return shots, q


def offset_ambiguity(q: QueryData, sh: Shot, win: SourceWindows, p: MatchParams) -> int:
    """Width (source frames) of the run of offsets that explain a cropped shot equally well.

    Only a cropped shot (query zoomed into the source, warp scale > 1.08) can
    line up with a different window of a panning source at another time. For
    each candidate offset the warp is re-estimated and the 128 px sharp score
    computed on three frames; the answer is how far the near-best scores
    extend around the chosen offset. Returns 0 when not cropped or not tested.
    """
    frames = np.arange(sh.q_start, sh.q_end)
    fr = [f for f in frames if f in q.sift]
    if len(fr) < 2 or sh.source is None:
        return 0
    fps_s = win.index.sources[sh.source]["fps"]
    a, b = sh.speed, sh.offset
    span = p.ambiguity_search / fps_s
    t_lo = a * q.times[fr[0]] + b - span - 0.5
    t_hi = a * q.times[fr[-1]] + b + span + 0.5
    st, _se, sg = win.get(sh.source, t_lo, t_hi)
    if len(st) < 4:
        return 0
    qimgs = {f: np.ascontiguousarray(q.sift[f][:, ::-1] if sh.mirrored else q.sift[f]) for f in fr}
    fm = fr[len(fr) // 2]
    jm = int(_nearest_idx(st, np.array([a * q.times[fm] + b]))[0])
    M = estimate_warp(qimgs[fm], sg[jm])
    if M is None:
        return 0
    scale = float(np.sqrt(abs(np.linalg.det(M[:, :2]))))
    if scale < 1.08:
        return 0
    probe = [fr[i] for i in np.unique(np.linspace(0, len(fr) - 1, 3).round().astype(int))]
    tq = np.array([q.times[f] for f in probe])

    def score(d):
        bb = b + d / fps_s
        js = _nearest_idx(st, a * tq + bb)
        if np.any(np.abs(st[js] - (a * tq + bb)) > 1.0 / fps_s):
            return None
        W = estimate_warp(qimgs[probe[1 if len(probe) > 2 else 0]], sg[int(js[1 if len(js) > 2 else 0])])
        if W is None:
            return None
        v = [_sharp_score(qimgs[f], sg[int(j)], W) for f, j in zip(probe, js)]
        return float(np.mean(v)) if min(v) > -1 else None

    step = 4
    grid = list(range(-int(p.ambiguity_search), int(p.ambiguity_search) + 1, step))
    sc = {d: score(d) for d in grid}
    if sc.get(0) is None:
        return 0
    best = max(v for v in sc.values() if v is not None)
    thr = best - 0.01
    lo = hi = 0
    while lo - step in sc and sc[lo - step] is not None and sc[lo - step] >= thr:
        lo -= step
    while hi + step in sc and sc[hi + step] is not None and sc[hi + step] >= thr:
        hi += step
    return int(max(-lo, hi))


def _continue_ok(r: Optional[dict], own: Shot, p: MatchParams, nb: Optional[Shot] = None) -> bool:
    """Adopt a neighbour's line if it explains this shot about as well as its own fit."""
    if r is None:
        return False
    if own.status != "matched":
        return _accepted(r["score"], r["pixel"], p.accept_neighbor, p)
    n_own = own.q_end - own.q_start
    if nb is not None and n_own <= p.short_piece and (nb.q_end - nb.q_start) >= 2 * n_own:
        # a short piece's own fit is weakly constrained; a much longer neighbour whose
        # line still explains it well (pixels) is the better evidence
        return r["pixel"] >= max(p.trust_pixel, own.pixel - p.short_piece_margin)
    return (r["score"] >= own.score - p.propagate_margin
            and (not p.pixel_refine or r["pixel"] >= own.pixel - p.propagate_margin))


def _propagate(shots: list[Shot], q: QueryData, index: Index, win: SourceWindows, p: MatchParams, rng) -> None:
    """False cuts split one source shot into pieces with slightly different fits.

    Walk forward and backward: if the line of a matched shot also explains the
    next shot (same source, mirror flag), the next shot adopts that line exactly,
    so the merge step later sees a continuous run. Unmatched shots may also
    adopt a neighbour's line at the lower `accept_neighbor` bar.
    """
    order = list(range(1, len(shots))), list(range(len(shots) - 2, -1, -1))
    for direction, idxs in zip((1, -1), order):
        for i in idxs:
            nb = shots[i - direction]
            sh = shots[i]
            if nb.status != "matched" or nb.source is None:
                continue
            if sh.status == "matched" and (sh.source != nb.source or sh.mirrored != nb.mirrored):
                # a different confident match; only override if the line fits much better
                pass
            line = Line(nb.source, nb.speed, nb.offset, 1.0, 1.0, nb.mirrored)
            r = try_line(q, np.arange(sh.q_start, sh.q_end), line, win, p, rng, fixed=True)
            if r is None:
                continue
            if sh.status == "matched" and sh.source == nb.source and sh.mirrored == nb.mirrored \
                    and abs(sh.speed - nb.speed) < 0.03 and abs(sh.offset - nb.offset) * index.sources[nb.source]["fps"] < 0.5:
                continue  # already on the same line
            if _continue_ok(r, sh, p, nb):
                r["offset"] = nb.offset  # keep the line exact so merging sees zero gap
                _apply(sh, r, q, index, p, neighbour=sh.status != "matched")


# ---------------------------------------------------------------- endpoint refinement

def _sharp_score(qimg: np.ndarray, simg: np.ndarray, M: np.ndarray, R: int = 128) -> float:
    """Intensity + gradient NCC of a warped source crop against a query crop at R px."""
    s = R / SIFT_SIZE
    Ms = M * s
    w = cv2.warpAffine(cv2.GaussianBlur(simg, (3, 3), 0), Ms, (R, R), flags=cv2.INTER_AREA).astype(np.float32)
    valid = cv2.warpAffine(np.ones_like(simg), Ms, (R, R), flags=cv2.INTER_NEAREST) > 0
    if valid.mean() < 0.3:
        return -1.0
    qq = cv2.resize(qimg, (R, R), interpolation=cv2.INTER_AREA).astype(np.float32)
    qq, w = cv2.GaussianBlur(qq, (0, 0), 1.0), cv2.GaussianBlur(w, (0, 0), 1.0)

    def grad(x):
        return np.hypot(cv2.Sobel(x, cv2.CV_32F, 1, 0), cv2.Sobel(x, cv2.CV_32F, 0, 1))

    return 0.5 * (_ncc(qq, w, valid) + _ncc(grad(qq), grad(w), valid))


def endpoint_refine(q: QueryData, frames: np.ndarray, mirrored: bool, a: float, b: float,
                    st: np.ndarray, sg: np.ndarray):
    """Re-estimate (speed, offset) from the best source frame at each end of the shot.

    Averaged similarity along a shot barely separates speeds in slow scenes;
    the first and last frames do. Returns (speed, offset, gain) or None when
    the ends are ambiguous or the warp cannot be estimated.
    """
    if len(frames) < 6 or len(st) < 4:
        return None
    f_first, f_last = int(frames[0]), int(frames[-1])
    if f_first not in q.sift or f_last not in q.sift:
        return None
    fps_s = 1.0 / max(1e-3, float(np.median(np.diff(st))))
    fm = int(frames[len(frames) // 2])
    fm = min((f for f in q.sift if frames[0] <= f <= frames[-1]), key=lambda f: abs(f - fm))
    qm = q.sift[fm][:, ::-1] if mirrored else q.sift[fm]
    jm = int(_nearest_idx(st, np.array([a * q.times[fm] + b]))[0])
    M = estimate_warp(np.ascontiguousarray(qm), sg[jm])
    if M is None:
        return None
    n_src = abs(a) * (q.times[f_last] - q.times[f_first]) * fps_s
    R = int(np.clip(0.35 * n_src, 3, 48))
    ends = []
    for f in (f_first, f_last):
        qi = np.ascontiguousarray(q.sift[f][:, ::-1] if mirrored else q.sift[f])
        j0 = int(_nearest_idx(st, np.array([a * q.times[f] + b]))[0])
        cand = range(max(0, j0 - R), min(len(st), j0 + R + 1))
        sc = {j: _sharp_score(qi, sg[j], M) for j in cand}
        best = max(sc, key=sc.get)
        top = sc[best]
        # ambiguity: a static scene matches a long run of frames about equally
        near = [j for j, v in sc.items() if v >= top - 0.003]
        if top < 0.5 or (max(near) - min(near)) > 2:
            return None
        ends.append((float(q.times[f]), float(st[best]), top - sc[j0]))
    (t0, s0, g0), (t1, s1, g1) = ends
    if t1 - t0 < 0.2:
        return None
    a2 = (s1 - s0) / (t1 - t0)
    if not (0.2 <= a2 <= 5):
        return None
    a2 = _snap_speed(a2, 0.03)
    b2 = 0.5 * (s0 + s1) - a2 * 0.5 * (t0 + t1)
    return a2, b2, g0 + g1


def trajectory_refine(q: QueryData, frames: np.ndarray, mirrored: bool, a: float, b: float,
                      st: np.ndarray, sg: np.ndarray, n_probe: int = 12):
    """Fit (speed, offset) to per-frame best source frames found with a sharp pixel score.

    Only frames with an unambiguous peak vote; a robust line fit over them
    gives the speed. Returns (speed, offset, n_inliers) or None.
    """
    fr = [f for f in frames if f in q.sift]
    if len(fr) < 6 or len(st) < 6:
        return None
    fps_s = 1.0 / max(1e-3, float(np.median(np.diff(st))))
    fm = fr[len(fr) // 2]
    qm = np.ascontiguousarray(q.sift[fm][:, ::-1] if mirrored else q.sift[fm])
    jm = int(_nearest_idx(st, np.array([a * q.times[fm] + b]))[0])
    M = estimate_warp(qm, sg[jm])
    if M is None:
        return None
    probe = [fr[i] for i in np.unique(np.linspace(0, len(fr) - 1, min(len(fr), n_probe)).round().astype(int))]
    span_src = a * (q.times[fr[-1]] - q.times[fr[0]]) * fps_s
    R = int(np.clip(0.4 * span_src, 3, 40))
    xs, ys = [], []
    for f in probe:
        qi = np.ascontiguousarray(q.sift[f][:, ::-1] if mirrored else q.sift[f])
        j0 = int(_nearest_idx(st, np.array([a * q.times[f] + b]))[0])
        sc = {j: _sharp_score(qi, sg[j], M) for j in range(max(0, j0 - R), min(len(st), j0 + R + 1))}
        if not sc:
            continue
        best = max(sc, key=sc.get)
        near = [j for j, v in sc.items() if v >= sc[best] - 0.004]
        if sc[best] < 0.5 or max(near) - min(near) > 2 or best in (j0 - R, j0 + R):
            continue
        xs.append(float(q.times[f]))
        ys.append(float(st[best]))
    if len(xs) < 5:
        return None
    xs, ys = np.array(xs), np.array(ys)
    if xs[-1] - xs[0] < 0.5 * (q.times[fr[-1]] - q.times[fr[0]]):
        return None
    tol = 1.5 / fps_s
    best = None
    for i in range(len(xs)):
        for j in range(i + 1, len(xs)):
            if xs[j] - xs[i] < 0.3:
                continue
            a2 = (ys[j] - ys[i]) / (xs[j] - xs[i])
            if not (0.2 <= a2 <= 5):
                continue
            ok = np.abs(ys - (a2 * xs + ys[i] - a2 * xs[i])) <= tol
            if best is None or ok.sum() > best.sum():
                best = ok
    if best is None or best.sum() < max(5, 0.6 * len(xs)):
        return None
    a2, b2 = np.polyfit(xs[best], ys[best], 1)
    if not (0.2 <= a2 <= 5):
        return None
    a2 = _simple_speed(float(a2), 0.03)
    if a2 is None:
        return None
    b2 = float(np.median(ys[best] - a2 * xs[best]))
    return a2, b2, int(best.sum())


SPEED_CANDIDATES = (0.5, 0.75, 1.0, 1.25, 1.5, 2.0)


def sharp_speed(q: QueryData, frames: np.ndarray, mirrored: bool, a: float, b: float,
                st: np.ndarray, sg: np.ndarray, p: MatchParams):
    """Compare common speeds with the 128 px sharp score; return (speed, offset) or None.

    For each candidate speed the source position of the shot middle is also
    searched (a wrong speed shifts the fitted middle by many frames, so a fixed
    pivot would score the right speed at the wrong place). The current speed is
    replaced only when the best other speed beats the best current-speed fit by
    sharp_speed_margin. Shots shorter than about 0.6 s are skipped.
    """
    fr = [f for f in frames if f in q.sift]
    if len(fr) < 4 or q.times[fr[-1]] - q.times[fr[0]] < 0.6:
        return None
    probe = [fr[i] for i in np.unique(np.linspace(0, len(fr) - 1, min(len(fr), 8)).round().astype(int))]
    fps_s = 1.0 / max(1e-3, float(np.median(np.diff(st))))
    tmid = 0.5 * (q.times[fr[0]] + q.times[fr[-1]])
    smid0 = a * tmid + b
    fm = min(fr, key=lambda f: abs(q.times[f] - tmid))
    qimg = {f: np.ascontiguousarray(q.sift[f][:, ::-1] if mirrored else q.sift[f]) for f in set(probe) | {fm}}
    jm = int(_nearest_idx(st, np.array([smid0]))[0])
    M = estimate_warp(qimg[fm], sg[jm])
    if M is None:
        return None
    tp = np.array([q.times[f] for f in probe]) - tmid
    cache: dict = {}

    def score(spd, smid):
        ts = smid + spd * tp
        if ts.min() < st[0] - 0.5 / fps_s or ts.max() > st[-1] + 0.5 / fps_s:
            return None
        js = tuple(int(j) for j in _nearest_idx(st, ts))
        if js not in cache:
            v = [_sharp_score(qimg[f], sg[j], M) for f, j in zip(probe, js)]
            cache[js] = float(np.mean(v)) if min(v) > -1 else None
        return cache[js]

    R = int(p.sharp_speed_pivot)

    def best_for(spd):
        best = (None, smid0)
        for d in range(-R, R + 1, 2):
            v = score(spd, smid0 + d / fps_s)
            if v is not None and (best[0] is None or v > best[0]):
                best = (v, smid0 + d / fps_s)
        if best[0] is None:
            return best
        c = best[1]
        for d in (-1, 1):
            v = score(spd, c + d / fps_s)
            if v is not None and v > best[0]:
                best = (v, c + d / fps_s)
        return best

    cur, cur_mid = best_for(a)
    if cur is None:
        return None
    best_s, best_a, best_mid = cur, a, cur_mid
    for spd in SPEED_CANDIDATES:
        if abs(spd - a) <= 0.03 * a:
            continue
        v, m = best_for(spd)
        if v is not None and v > best_s:
            best_s, best_a, best_mid = v, spd, m
    if best_a == a or best_s < cur + p.sharp_speed_margin:
        return None
    return best_a, best_mid - best_a * tmid
