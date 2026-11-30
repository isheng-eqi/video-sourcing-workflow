"""Frame embedding with the SSCD copy-detection model (Pizzi et al., CVPR 2022).

SSCD descriptors are trained to be invariant to crops, colour changes, blur,
overlays and re-encoding, which are the edits typically applied to source
footage in a cut. Descriptors are L2-normalised, so the inner product is the
cosine similarity.
"""
from __future__ import annotations

import os
import warnings
from typing import Iterable, Iterator

import numpy as np
import torch

MODEL_URL = "https://dl.fbaipublicfiles.com/sscd-copy-detection/sscd_disc_mixup.torchscript.pt"
_MEAN = torch.tensor([0.485, 0.456, 0.406]).view(1, 3, 1, 1)
_STD = torch.tensor([0.229, 0.224, 0.225]).view(1, 3, 1, 1)
INPUT = 224


def default_model_path() -> str:
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.environ.get("SHOTMATCH_MODEL", os.path.join(here, "models", "sscd_disc_mixup.torchscript.pt"))


def pick_device(pref: str = "auto") -> str:
    if pref != "auto":
        return pref
    if torch.backends.mps.is_available():
        return "mps"
    if torch.cuda.is_available():
        return "cuda"
    return "cpu"


class Embedder:
    def __init__(self, model_path: str | None = None, device: str = "auto", batch: int = 64):
        path = model_path or default_model_path()
        if not os.path.exists(path):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            torch.hub.download_url_to_file(MODEL_URL, path)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            self.model = torch.jit.load(path, map_location="cpu").eval()
        self.device = pick_device(device)
        self.model = self.model.to(self.device)
        self.mean = _MEAN.to(self.device)
        self.std = _STD.to(self.device)
        self.batch = batch
        self.dim = 512

    @torch.no_grad()
    def embed_array(self, frames: np.ndarray) -> np.ndarray:
        """frames: uint8 (N, H, W, 3) RGB already resized to INPUT x INPUT."""
        if len(frames) == 0:
            return np.zeros((0, self.dim), np.float32)
        out = []
        for i in range(0, len(frames), self.batch):
            x = torch.from_numpy(np.ascontiguousarray(frames[i : i + self.batch])).to(self.device)
            x = x.permute(0, 3, 1, 2).float().div_(255.0)
            x = (x - self.mean) / self.std
            y = self.model(x)
            y = torch.nn.functional.normalize(y, dim=1)
            out.append(y.float().cpu().numpy())
        return np.concatenate(out).astype(np.float32)

    def embed_stream(self, it: Iterable[tuple[float, np.ndarray]]) -> tuple[np.ndarray, np.ndarray]:
        """Consume (time, frame) pairs, return (times, embeddings)."""
        times: list[float] = []
        embs: list[np.ndarray] = []
        buf: list[np.ndarray] = []
        for t, img in it:
            times.append(t)
            buf.append(img)
            if len(buf) >= self.batch * 4:
                embs.append(self.embed_array(np.stack(buf)))
                buf = []
        if buf:
            embs.append(self.embed_array(np.stack(buf)))
        e = np.concatenate(embs) if embs else np.zeros((0, self.dim), np.float32)
        return np.asarray(times, np.float64), e


def batched(it: Iterator, n: int) -> Iterator[list]:
    buf = []
    for x in it:
        buf.append(x)
        if len(buf) == n:
            yield buf
            buf = []
    if buf:
        yield buf
