"""AvazNevis transcription for local apps and the private radio review worker."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
from dataclasses import asdict
from functools import lru_cache
from pathlib import Path

import numpy as np

from . import align, language, media, persian_singing, persian_vowels, transcribe
from .config import Settings
from .device import torch_device

log = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def revision() -> str:
    """Include the installed inference code and trained selectors in review receipts."""
    h = hashlib.sha256()
    for name in (
        "persian_asr.py",
        "transcribe.py",
        "align.py",
        "vocals.py",
        "persian_singing.py",
        "persian_selector.json",
        "persian_spacing.safetensors",
        "persian_acoustic.safetensors",
        "persian_vowels.py",
    ):
        h.update(Path(__file__).with_name(name).read_bytes())
    return h.hexdigest()


def profile(settings) -> str:
    opts = asdict(
        transcribe.options(settings, language.LANGUAGES["fa"], settings["device"], speech=True)
    )
    for name in ("model_mlx", "model_faster", "compute_type"):
        del opts[name]
    return hashlib.sha256(json.dumps([revision(), opts], sort_keys=True).encode()).hexdigest()


def label(s):
    models = "AvazNevis · " + s["asr_model_hf"]
    if s["asr_persian_vowels"]:
        models += " + " + persian_vowels.MODEL
    return models


def options(s, device):
    opts = transcribe.options(s, language.LANGUAGES["fa"], device, speech=True)
    if opts.backend not in ("transformers", "auto") or opts.model_hf != persian_singing.MODEL_ID:
        raise ValueError("Choose AvazNevis and the transformers backend under Transcription.")
    return opts


def recognize(wave: np.ndarray, s, device: str) -> dict:
    if wave.ndim != 1 or not wave.size or not np.isfinite(wave).all():
        raise ValueError("Expected a nonempty, mono 16 kHz recording.")
    opts = options(s, device)
    lyrics, model, stats = transcribe.transcribe(wave, opts)
    if model != persian_singing.MODEL_ID:
        raise ValueError("AvazNevis returned a different recognizer.")
    timed = stats.timed
    if timed is None and lyrics.lines:
        if stats.emissions is None:
            raise ValueError("AvazNevis returned no timing evidence.")
        timed, _ = align.align(stats.emissions, lyrics, s["align_min_score"], align.PASSAGE_PAD_S)
    words = [asdict(word) for line in (timed or lyrics).lines for word in line.words]
    gap = max((b["start"] - a["end"] for a, b in zip(words, words[1:], strict=False)), default=0)
    return {
        "model": model,
        "profile": profile(s),
        "text": lyrics.plain_text(),
        "words": words,
        "gap_ms": round(gap * 1000),
        "vowel_model": stats.vowel_model,
        "vowel_marks": stats.vowel_marks,
        "incomplete": bool(stats.empty_chunks or stats.implausible_chunks),
    }


def pcm_frames(stream):
    """Dictate IPC. Each 16 kHz mono float32 frame starts with its uint32 LE sample count."""
    while header := stream.read(4):
        count = int.from_bytes(header, "little")
        if len(header) != 4 or not count:
            raise ValueError("Invalid PCM frame header.")
        data = stream.read(count * 4)
        if len(data) != count * 4:
            raise ValueError("Incomplete PCM audio.")
        yield np.frombuffer(data, dtype="<f4").copy()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="*", type=Path)
    parser.add_argument("--stream", action="store_true", help="Read JSON filenames on stdin")
    parser.add_argument("--pcm", action="store_true", help="Stream framed mono 16 kHz PCM")
    args = parser.parse_args()
    if sum((bool(args.files), args.stream, args.pcm)) != 1:
        parser.error("Supply files or choose one streaming mode.")
    try:
        if args.pcm:
            options(Settings(), "cpu")
            print(json.dumps({"protocol": 1, "model": persian_singing.MODEL_ID}), flush=True)
            waves = pcm_frames(sys.stdin.buffer)
        else:
            paths = (Path(json.loads(line)) for line in sys.stdin) if args.stream else args.files
            waves = (media.decode(path, transcribe.SR, 1).ravel().copy() for path in paths)
        for wave in waves:
            s = Settings()
            result = recognize(wave, s, torch_device(s["device"]))
            print(json.dumps(result, ensure_ascii=False), flush=True)
    except Exception as exc:
        log.error(
            "Persian audio transcription failed (%s). Check the recording, AvazNevis "
            "settings and locally installed models.",
            type(exc).__name__,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
