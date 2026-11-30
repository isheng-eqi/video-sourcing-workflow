"""Video probing and decoding helpers built on PyAV.

All times are seconds relative to the container start_time, which is the same
reference ffmpeg uses for input `-ss`, so a time found here can be passed to
ffmpeg directly.
"""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from fractions import Fraction
from functools import lru_cache
from typing import Iterator, Optional

import av
import numpy as np

VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".avi", ".m4v", ".webm", ".flv", ".ts", ".mts", ".m2ts", ".wmv", ".mpg", ".mpeg"}


def ffmpeg_exe() -> str:
    env = os.environ.get("SHOTMATCH_FFMPEG")
    if env:
        return env
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    import imageio_ffmpeg

    return imageio_ffmpeg.get_ffmpeg_exe()


@dataclass
class VideoInfo:
    path: str
    width: int
    height: int
    fps: float  # average frame rate
    duration: float
    start_time: float
    has_audio: bool


def probe(path: str) -> VideoInfo:
    with av.open(path) as c:
        vs = c.streams.video[0]
        rate = vs.average_rate or vs.guessed_rate or Fraction(25)
        start = (c.start_time or 0) / 1e6
        if c.duration:
            dur = c.duration / 1e6
        elif vs.duration and vs.time_base:
            dur = float(vs.duration * vs.time_base)
        else:
            dur = 0.0
        return VideoInfo(
            path=path,
            width=vs.codec_context.width,
            height=vs.codec_context.height,
            fps=float(rate),
            duration=dur,
            start_time=start,
            has_audio=len(c.streams.audio) > 0,
        )


def scaled_size(w: int, h: int, short_side: Optional[int] = None, width: Optional[int] = None) -> tuple[int, int]:
    if width:
        nw, nh = width, round(h * width / w)
    elif short_side:
        if w <= h:
            nw, nh = short_side, round(h * short_side / w)
        else:
            nw, nh = round(w * short_side / h), short_side
    else:
        return w, h
    return max(2, nw // 2 * 2), max(2, nh // 2 * 2)


def iter_frames(
    path: str,
    sample_fps: Optional[float] = None,
    start: Optional[float] = None,
    end: Optional[float] = None,
    size: Optional[tuple[int, int]] = None,
    fmt: str = "rgb24",
) -> Iterator[tuple[float, np.ndarray]]:
    """Yield (time, frame) pairs in presentation order.

    sample_fps: keep at most this many frames per second (None = every frame).
    start/end: time window [start, end) in container-relative seconds.
    size: (w, h) output size; None = native.
    """
    with av.open(path) as c:
        vs = c.streams.video[0]
        vs.thread_type = "AUTO"
        t0 = (c.start_time or 0) / 1e6
        tb = vs.time_base
        if start is not None and start > 0.5:
            c.seek(int((start + t0 - 0.5) / tb), stream=vs, backward=True, any_frame=False)
        step = 1.0 / sample_fps if sample_fps else 0.0
        next_t = None
        fallback_dt = 1.0 / float(vs.average_rate or 25)
        last_t = None
        for frame in c.decode(vs):
            if frame.pts is None:
                t = last_t + fallback_dt if last_t is not None else 0.0
            else:
                t = float(frame.pts * tb) - t0
            last_t = t
            if start is not None and t < start - 1e-4:
                continue
            if end is not None and t >= end - 1e-4:
                break
            if step:
                if next_t is not None and t < next_t - 1e-4:
                    continue
                next_t = (next_t if next_t is not None else t) + step
                while next_t <= t:
                    next_t += step
            if size:
                img = frame.to_ndarray(width=size[0], height=size[1], format=fmt)
            else:
                img = frame.to_ndarray(format=fmt)
            yield t, img


@lru_cache(maxsize=64)
def _frame_times_cached(path: str, mtime: float, fsize: int) -> np.ndarray:
    with av.open(path) as c:
        vs = c.streams.video[0]
        t0 = (c.start_time or 0) / 1e6
        ts = [float(p.pts * vs.time_base) - t0 for p in c.demux(vs) if p.pts is not None and p.size > 0]
    ts.sort()
    return np.asarray(ts, dtype=np.float64)


def frame_times(path: str) -> np.ndarray:
    """Exact presentation times of every video frame (demux only, no decode)."""
    st = os.stat(path)
    return _frame_times_cached(os.path.abspath(path), st.st_mtime, st.st_size)


def time_to_frame(times: np.ndarray, t: float) -> int:
    """Index of the frame on screen at time t (last frame with pts <= t)."""
    i = int(np.searchsorted(times, t + 1e-6, side="right")) - 1
    return max(0, min(len(times) - 1, i))


def nearest_frame(times: np.ndarray, t: float) -> int:
    i = int(np.searchsorted(times, t))
    if i <= 0:
        return 0
    if i >= len(times):
        return len(times) - 1
    return i if abs(times[i] - t) < abs(times[i - 1] - t) else i - 1


def sample_gray(path: str, n: int = 24, width: int = 320, start: float = 0.0, end: Optional[float] = None) -> np.ndarray:
    """n grayscale frames spread evenly over [start, end), shape (n, h, w) uint8."""
    info = probe(path)
    end = info.duration if end is None else min(end, info.duration)
    span = max(0.0, end - start)
    w, h = scaled_size(info.width, info.height, width=width)
    out = []
    if span < 60 or n <= 1:
        # short clip: one sequential pass
        step = max(span / max(n, 1), 1e-3)
        for _t, img in iter_frames(path, sample_fps=1.0 / step, start=start, end=end, size=(w, h), fmt="gray"):
            out.append(img)
            if len(out) >= n:
                break
    else:
        with av.open(path) as c:
            vs = c.streams.video[0]
            t0 = (c.start_time or 0) / 1e6
            for k in range(n):
                t = start + span * (k + 0.5) / n
                c.seek(int((t + t0) / vs.time_base), stream=vs, backward=True)
                for frame in c.decode(vs):
                    out.append(frame.to_ndarray(width=w, height=h, format="gray"))
                    break
    if not out:
        raise RuntimeError(f"could not decode frames from {path}")
    return np.stack(out)


def _edge_run(mask: np.ndarray) -> tuple[int, int]:
    """Length of True runs touching each end of a 1-D boolean mask."""
    n = len(mask)
    a = 0
    while a < n and mask[a]:
        a += 1
    b = 0
    while b < n - a and mask[n - 1 - b]:
        b += 1
    return a, b


def black_box(gray: np.ndarray, thr: float = 18.0, frac: float = 0.8) -> tuple[float, float, float, float]:
    """Content box (x0, y0, x1, y1 as fractions) excluding static black borders.

    A row/column is border if it is dark (mean < thr) in at least `frac` of the frames
    and the dark run touches the frame edge. Subtitles burned into the bar only appear
    in some frames, so they do not stop a bar from being detected.
    """
    n, h, w = gray.shape
    g = gray.astype(np.float32)
    # a bar is dark AND flat: its brighter pixels stay dark too (vignettes and night
    # scenes have texture, so their 90th percentile is much higher)
    import cv2

    row_hi = np.percentile(g, 90, axis=2)
    col_hi = np.percentile(g, 90, axis=1)
    row_dark = ((g.mean(axis=2) < thr) & (row_hi < thr + 18)).mean(axis=0) >= frac
    col_dark = ((g.mean(axis=1) < thr) & (col_hi < thr + 18)).mean(axis=0) >= frac
    # bars are also flat: the time-median image has no edges there (noise averages
    # out), while dark content keeps its structure
    med = cv2.GaussianBlur(np.median(g, axis=0).astype(np.float32), (3, 3), 0)
    grad = np.hypot(cv2.Sobel(med, cv2.CV_32F, 1, 0), cv2.Sobel(med, cv2.CV_32F, 0, 1))
    row_dark &= np.percentile(grad, 95, axis=1) < 12
    col_dark &= np.percentile(grad, 95, axis=0) < 12
    top, bot = _edge_run(row_dark)
    left, right = _edge_run(col_dark)
    # letterbox / pillarbox / pad bars are symmetric; a one-sided "bar" is dark content
    def sym(x, y, size):
        if abs(x - y) <= max(2, 0.02 * size):
            return x, y
        m = min(x, y)
        return m, m
    top, bot = sym(top, bot, h)
    left, right = sym(left, right, w)
    box = (left / w, top / h, 1 - right / w, 1 - bot / h)
    if box[2] - box[0] < 0.3 or box[3] - box[1] < 0.3:
        return (0.0, 0.0, 1.0, 1.0)
    # shave one extra pixel row/col to avoid the soft edge of the bar
    px, py = 1.0 / w, 1.0 / h
    return (box[0] + (px if left else 0), box[1] + (py if top else 0),
            box[2] - (px if right else 0), box[3] - (py if bot else 0))


def sharp_box(gray: np.ndarray, box=(0.0, 0.0, 1.0, 1.0), ratio: float = 0.3) -> Optional[tuple[float, float, float, float]]:
    """Detect a sharp foreground band inside a blurred fill (vertical/square reposts).

    Returns the band as fractions, or None if no blurred fill is found.
    """
    import cv2

    n, h, w = gray.shape
    x0, y0, x1, y1 = int(box[0] * w), int(box[1] * h), int(round(box[2] * w)), int(round(box[3] * h))
    g = gray[:, y0:y1, x0:x1].astype(np.float32)
    lap = np.stack([np.abs(cv2.Laplacian(f, cv2.CV_32F, ksize=3)) for f in g]).mean(axis=0)
    out = []
    for axis, size in ((1, g.shape[1]), (0, g.shape[2])):
        prof = lap.mean(axis=axis)
        prof = np.convolve(prof, np.ones(5) / 5, mode="same")
        ref = np.percentile(prof, 75)
        if ref <= 1e-3:
            return None
        a, b = _edge_run(prof < ratio * ref)
        out.append((a / size, 1 - b / size))
    (ty, by), (lx, rx) = out
    if (by - ty) > 0.93 and (rx - lx) > 0.93:
        return None
    if by - ty < 0.2 or rx - lx < 0.2:
        return None
    bw, bh = box[2] - box[0], box[3] - box[1]
    return (box[0] + lx * bw, box[1] + ty * bh, box[0] + rx * bw, box[1] + by * bh)


def crop_resize(img: np.ndarray, box, size: int) -> np.ndarray:
    import cv2

    h, w = img.shape[:2]
    x0, y0 = int(round(box[0] * w)), int(round(box[1] * h))
    x1, y1 = max(x0 + 2, int(round(box[2] * w))), max(y0 + 2, int(round(box[3] * h)))
    return cv2.resize(img[y0:y1, x0:x1], (size, size), interpolation=cv2.INTER_AREA)


def list_videos(paths: list[str]) -> list[str]:
    out: list[str] = []
    for p in paths:
        if os.path.isdir(p):
            for root, _dirs, files in os.walk(p):
                for f in sorted(files):
                    if os.path.splitext(f)[1].lower() in VIDEO_EXTS and not f.startswith("."):
                        out.append(os.path.join(root, f))
        elif os.path.isfile(p):
            out.append(p)
        else:
            raise FileNotFoundError(p)
    return sorted(dict.fromkeys(os.path.abspath(x) for x in out))


def timecode(t: float, fps: float) -> str:
    """HH:MM:SS:FF (non-drop) using the nearest integer frame rate for FF."""
    nf = max(1, round(fps))
    total = int(round(t * fps))
    ff = total % nf
    s = total // nf
    return f"{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}:{ff:02d}"


def hms(t: float) -> str:
    s = max(0.0, t)
    return f"{int(s // 3600):02d}:{int(s // 60 % 60):02d}:{s % 60:06.3f}"
