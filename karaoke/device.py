"""Pick the torch device from the 'device' setting."""

from __future__ import annotations

import platform
import sys


def is_apple_silicon() -> bool:
    return sys.platform == "darwin" and platform.machine() == "arm64"


def torch_device(setting: str) -> str:
    import torch

    if setting == "auto":
        if torch.backends.mps.is_available():
            return "mps"
        if torch.cuda.is_available():
            return "cuda"
        return "cpu"
    if setting == "mps" and not torch.backends.mps.is_available():
        raise RuntimeError("Device 'mps' was selected in Settings but Apple GPU is not available")
    if setting == "cuda" and not torch.cuda.is_available():
        raise RuntimeError("Device 'cuda' was selected in Settings but no CUDA GPU is available")
    return setting
