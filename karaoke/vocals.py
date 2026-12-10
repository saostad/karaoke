"""Find where the singer is singing, from the loudness of the isolated vocal track."""

from __future__ import annotations

import numpy as np

FRAME_S = 0.05  # analysis hop (algorithmic constant)


def frame_rms(audio: np.ndarray, sr: int) -> np.ndarray:
    hop = int(sr * FRAME_S)
    n = len(audio) // hop
    if n == 0:
        return np.zeros(0, dtype=np.float32)
    frames = audio[: n * hop].reshape(n, hop)
    return np.sqrt(np.mean(frames.astype(np.float64) ** 2, axis=1)).astype(np.float32)


def loudness(audio: np.ndarray, sr: int) -> tuple[np.ndarray, float]:
    """How loud the voice is every 10 ms (over the 50 ms around it), and those 10 ms in seconds."""
    hop, half = sr // 100, sr // 40
    total = np.concatenate([[0.0], np.cumsum(audio.astype(np.float64) ** 2)])
    middle = np.arange(len(audio) // hop) * hop + hop // 2
    low, high = np.maximum(middle - half, 0), np.minimum(middle + half, len(audio))
    return np.sqrt((total[high] - total[low]) / (high - low)), hop / sr


def vocal_regions(audio: np.ndarray, sr: int, threshold_ratio: float, min_gap_s: float,
                  min_region_s: float = 0.4) -> list[tuple[float, float]]:
    """Return (start, end) seconds of sung regions. Gaps shorter than min_gap_s are merged."""
    rms = frame_rms(audio, sr)
    if rms.size == 0 or float(rms.max()) == 0.0:
        return []
    loud = rms >= threshold_ratio * float(np.percentile(rms, 95))
    regions: list[list[float]] = []
    start = None
    for i, on in enumerate(np.append(loud, False)):
        if on and start is None:
            start = i
        elif not on and start is not None:
            regions.append([start * FRAME_S, i * FRAME_S])
            start = None
    merged: list[list[float]] = []
    for r in regions:
        if merged and r[0] - merged[-1][1] < min_gap_s:
            merged[-1][1] = r[1]
        else:
            merged.append(r)
    pad = min_gap_s / 4
    total = len(audio) / sr
    return [(max(0.0, a - pad), min(total, b + pad)) for a, b in merged if b - a >= min_region_s]


def split_long(audio: np.ndarray, sr: int, regions: list[tuple[float, float]],
               max_chunk_s: float) -> list[tuple[float, float]]:
    """Split regions longer than max_chunk_s at their quietest point (a breath)."""
    rms = frame_rms(audio, sr)
    out: list[tuple[float, float]] = []
    stack = list(reversed(regions))
    while stack:
        a, b = stack.pop()
        if b - a <= max_chunk_s:
            out.append((a, b))
            continue
        lo = int((a + max_chunk_s * 0.5) / FRAME_S)
        hi = min(int((a + max_chunk_s) / FRAME_S), len(rms))
        cut = (lo + int(np.argmin(rms[lo:hi]))) * FRAME_S if hi > lo else a + max_chunk_s
        out.append((a, cut))
        stack.append((cut, b))
    return out
