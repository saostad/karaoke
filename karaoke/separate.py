"""Vocal / instrumental separation.

Two engines:
- demucs-mlx: Demucs (htdemucs_ft by default) running natively on the Apple GPU via MLX.
  Fast enough for a 5-minute song in seconds.
- audio-separator: python-audio-separator with any UVR model (BS-RoFormer etc.), PyTorch.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass

import numpy as np

from .config import data_dir
from .device import is_apple_silicon

log = logging.getLogger(__name__)

SAMPLE_RATE = 44100
_lock = threading.Lock()
_cache: dict[tuple, object] = {}


@dataclass
class SeparatorOptions:
    engine: str = "auto"  # auto | demucs-mlx | audio-separator
    mlx_model: str = "htdemucs_ft"
    mlx_shifts: int = 1
    model: str = "auto"  # audio-separator model file, or auto (see resolve_uvr_model)
    segment_size: int = 256
    overlap: int = 2


def resolve_engine(setting: str) -> str:
    if setting == "auto":
        return "demucs-mlx" if is_apple_silicon() else "audio-separator"
    if setting == "demucs-mlx" and not is_apple_silicon():
        raise RuntimeError("Vocal separation engine 'demucs-mlx' needs an Apple Silicon Mac; "
                           "choose another engine in Settings")
    return setting


# audio-separator models picked by "auto". Measured 2026-12-08 on 8 CPU threads (M1 Pro, GPU
# off), 5-minute song: htdemucs ~3.4 min, BS-RoFormer ~9 min, htdemucs_ft ~12 min. On an
# NVIDIA GPU BS-RoFormer (the cleanest vocals) takes well under a minute.
GPU_MODEL = "model_bs_roformer_ep_317_sdr_12.9755.ckpt"
CPU_MODEL = "htdemucs.yaml"


def resolve_uvr_model(model: str) -> str:
    """The audio-separator model to load: auto = BS-RoFormer on a CUDA GPU, else htdemucs."""
    if model != "auto":
        return model
    import torch

    return GPU_MODEL if torch.cuda.is_available() else CPU_MODEL


def model_label(opts: SeparatorOptions) -> str:
    engine = resolve_engine(opts.engine)
    return f"demucs-mlx:{opts.mlx_model}" if engine == "demucs-mlx" \
        else f"audio-separator:{resolve_uvr_model(opts.model)}"


def _uvr(opts: SeparatorOptions):
    model = resolve_uvr_model(opts.model)
    key = ("uvr", model, opts.segment_size, opts.overlap)
    if key not in _cache:
        from audio_separator.separator import Separator

        _cache.clear()  # keep only one separator model in memory
        sep = Separator(
            log_level=logging.WARNING,
            model_file_dir=str(data_dir() / "models" / "separator"),
            sample_rate=SAMPLE_RATE,
            mdxc_params={"segment_size": opts.segment_size, "override_model_segment_size": False,
                         "batch_size": 1, "overlap": opts.overlap, "pitch_shift": 0},
        )
        sep.load_model(model_filename=model)
        _cache[key] = sep
    return _cache[key]


def _mlx(opts: SeparatorOptions):
    # MLX evaluates on the stream of the thread that built the model, so the cache is
    # per thread (the pipeline always runs on one worker thread).
    key = ("mlx", opts.mlx_model, opts.mlx_shifts, threading.get_ident())
    if key not in _cache:
        from demucs_mlx import Separator

        _cache.clear()
        stem = "vocals" if opts.mlx_model == "htdemucs_ft" else None
        _cache[key] = Separator(model=opts.mlx_model, shifts=opts.mlx_shifts, stem=stem)
    return _cache[key]


def _split_stems(audio: np.ndarray, stems: dict[str, np.ndarray], label: str
                 ) -> tuple[np.ndarray, np.ndarray]:
    by_name = {k.lower(): v for k, v in stems.items()}
    vocals = by_name.get("vocals")
    if vocals is None:
        raise RuntimeError(f"Model {label} produced no vocals stem (got: {', '.join(stems)})")
    n = min(len(audio), len(vocals))
    vocals = vocals[:n]
    instrumental = by_name.get("instrumental")
    if instrumental is None:
        others = [v[:n] for k, v in by_name.items() if k != "vocals"]
        # Single-stem models: the instrumental is everything that isn't the voice.
        instrumental = np.sum(others, axis=0) if others else audio[:n] - vocals
    return vocals.astype(np.float32), instrumental.astype(np.float32)


def separate(audio: np.ndarray, opts: SeparatorOptions) -> tuple[np.ndarray, np.ndarray]:
    """audio: float32 (frames, 2) at 44.1 kHz. Returns (vocals, instrumental), same shape."""
    engine = resolve_engine(opts.engine)
    with _lock:
        if engine == "demucs-mlx":
            sep = _mlx(opts)
            if sep.samplerate != SAMPLE_RATE:
                raise RuntimeError(f"Demucs model {opts.mlx_model} expects {sep.samplerate} Hz")
            _, raw = sep.separate_tensor(np.ascontiguousarray(audio.T, dtype=np.float32))
            stems = {k: np.asarray(v).T for k, v in raw.items()}  # (channels, t) -> (t, channels)
        else:
            stems = _uvr(opts).separate_numpy(audio, SAMPLE_RATE)
    return _split_stems(audio, stems, model_label(opts))
