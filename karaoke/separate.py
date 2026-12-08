"""Vocal / instrumental separation with python-audio-separator (BS-RoFormer by default)."""

from __future__ import annotations

import logging
import threading

import numpy as np

from .config import data_dir

log = logging.getLogger(__name__)

SAMPLE_RATE = 44100
_lock = threading.Lock()
_cache: dict[tuple, object] = {}


def _separator(model: str, segment_size: int):
    key = (model, segment_size)
    if key not in _cache:
        from audio_separator.separator import Separator

        _cache.clear()  # keep only one separator model in memory
        sep = Separator(
            log_level=logging.WARNING,
            model_file_dir=str(data_dir() / "models" / "separator"),
            sample_rate=SAMPLE_RATE,
            mdxc_params={"segment_size": segment_size, "override_model_segment_size": False,
                         "batch_size": 1, "overlap": 8, "pitch_shift": 0},
        )
        sep.load_model(model_filename=model)
        _cache[key] = sep
    return _cache[key]


def separate(audio: np.ndarray, model: str, segment_size: int) -> tuple[np.ndarray, np.ndarray]:
    """Return (vocals, instrumental) as float32 (frames, 2) arrays at 44.1 kHz."""
    with _lock:
        sep = _separator(model, segment_size)
        stems = sep.separate_numpy(audio, SAMPLE_RATE)
    by_name = {k.lower(): v for k, v in stems.items()}
    vocals = by_name.get("vocals")
    if vocals is None:
        raise RuntimeError(f"Model {model} produced no vocals stem (got: {', '.join(stems)})")
    instrumental = by_name.get("instrumental")
    if instrumental is None:
        others = [v for k, v in by_name.items() if k != "vocals"]
        if others:
            instrumental = np.sum(others, axis=0)
        else:
            n = min(len(audio), len(vocals))
            instrumental = audio[:n] - vocals[:n]
    return vocals.astype(np.float32), instrumental.astype(np.float32)
