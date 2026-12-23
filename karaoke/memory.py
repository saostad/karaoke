"""Free AI models from memory between pipeline steps.

Each step module keeps its loaded model in a module-level cache so a step can reuse it
across passages. release_models() empties those caches and returns the freed memory to the
system (Python GC, PyTorch MPS/CUDA allocator caches, MLX buffer cache). It only touches
libraries that are already imported, so it never loads torch or mlx just to free them.
"""

from __future__ import annotations

import gc
import logging
import sys

log = logging.getLogger(__name__)


def _drop_caches() -> int:
    from . import align, separate, transcribe

    dropped = 0
    for mod in (separate, transcribe, align):
        with mod._lock:  # never pull a model out from under a running step
            dropped += len(mod._cache)
            mod._cache.clear()
    singing = sys.modules.get(f"{__package__}.persian_singing")
    if singing is not None:
        dropped += singing.music_model.cache_info().currsize
        singing.music_model.cache_clear()
        if getattr(singing, "_context_model", None) is not None:
            dropped += singing._context_model.cache_info().currsize
            singing._context_model.cache_clear()
    vowels = sys.modules.get(f"{__package__}.persian_vowels")
    if vowels is not None:
        dropped += vowels.load.cache_info().currsize
        vowels.load.cache_clear()
    holder = getattr(sys.modules.get("mlx_whisper.transcribe"), "ModelHolder", None)
    if holder is not None and holder.model is not None:  # mlx-whisper's own cache
        holder.model = None
        holder.model_path = None
        dropped += 1
    return dropped


def release_models() -> int:
    """Unload every cached model and return accelerator memory. Returns models unloaded."""
    dropped = _drop_caches()
    gc.collect()
    torch = sys.modules.get("torch")
    if torch is not None:
        if torch.backends.mps.is_available():
            torch.mps.empty_cache()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    mx = sys.modules.get("mlx.core")
    if mx is not None:
        mx.clear_cache()
    log.info("models released", extra={"models": dropped})
    return dropped
