"""Lyrics transcription. Engines:
- transformers (default): any Hugging Face Whisper-style model. Default BuzzASR/persian, a
  Persian Whisper-large-v3 fine-tune that beat Whisper-large-v3 and the Cohere Transcribe
  Persian fine-tunes on our sung-Persian bake-off. Gives text only; the alignment step
  times every word.
- mlx (Apple Silicon) / faster-whisper: stock Whisper with its own word timestamps.

Strategy for sung Persian (each part fixed a real failure on test songs):
- Only the sung regions of the isolated vocal track are transcribed, in chunks cut at
  breaths. Whisper scores singing as "no speech", so its own speech filter is not used;
  loudness of the vocal stem decides instead, which also stops hallucinations in silence.
- Whisper often answers a sung chunk with "موسیقی" ("music") instead of the lyrics. Chunks
  containing such a word are retried with the 'Words to suppress' banned, and the result
  with more real words is kept.
- Whisper's phrase segments become lyric lines (long ones are split evenly). With the
  transformers engine each passage is one line until alignment splits it at pauses.
- If a passage's text loops (high zlib compression ratio), it is decoded again with
  repetition guards on. They are off by default because song choruses repeat legitimately.

Produces a typed `Lyrics` draft plus the model id, for provenance.
"""

from __future__ import annotations

import logging
import math
import re
import threading
import zlib
from dataclasses import dataclass, field, replace

import numpy as np

from .device import is_apple_silicon
from .lyrics import Line, Lyrics, Word
from .vocals import split_long, vocal_regions

log = logging.getLogger(__name__)
_lock = threading.Lock()
_cache: dict[tuple, object] = {}
SR = 16000


@dataclass
class AsrOptions:
    backend: str
    model_hf: str
    model_mlx: str
    model_faster: str
    compute_type: str
    language: str
    beam_size: int
    condition_on_previous: bool
    initial_prompt: str
    suppress_words: str
    max_words_per_line: int
    vad_threshold: float
    vad_min_gap: float
    chunk_seconds: float
    repetition_penalty: float = 1.0
    no_repeat_ngram: int = 0
    loop_compression_ratio: float = 3.0
    loop_repetition_penalty: float = 1.2
    loop_no_repeat_ngram: int = 3
    loop_temperature: float = 0.4
    max_words_per_second: float = 6.0  # more than this cannot have been sung: made-up text
    hf_force_language: bool = True  # tell the model the language instead of letting it guess
    hf_timestamps: bool = True  # timestamp mode: Whisper-style models stay silent on music
    device: str = "cpu"  # torch device from Settings; faster-whisper uses cuda or cpu


@dataclass
class AsrStats:
    chunks: int = 0
    retried_chunks: int = 0
    loop_retries: int = 0
    empty_chunks: list[tuple[float, float]] = field(default_factory=list)
    # Passages whose text was far too long to have been sung in them (made-up text).
    implausible_chunks: list[tuple[float, float]] = field(default_factory=list)
    # Settings that were on but the model does not support, so they were skipped.
    unsupported_options: list[str] = field(default_factory=list)
    estimated_timing: bool = False  # word times are spread evenly until alignment runs


def resolve_backend(setting: str) -> str:
    if setting == "auto":
        return "transformers"
    if setting == "mlx" and not is_apple_silicon():
        raise RuntimeError("Transcription engine 'mlx' needs an Apple Silicon Mac; "
                           "choose another engine in Settings")
    return setting


_PUNCT = "،,.!?؟«»\"'…:;()[]"


def _clean(text: str) -> str:
    return text.strip().strip(_PUNCT)


def _suppress_list(opts: AsrOptions) -> list[str]:
    return [w.strip() for w in re.split(r"[,،\n]", opts.suppress_words) if w.strip()]


def _has_banned(segments: list[list[Word]], banned: list[str]) -> bool:
    words = [w.text for seg in segments for w in seg if w.text]
    return not words or any(w in banned for w in words)


def _real_words(segments: list[list[Word]], banned: list[str]) -> int:
    return sum(1 for seg in segments for w in seg if w.text and w.text not in banned)


def compression_ratio(text: str) -> float:
    raw = text.encode("utf-8")
    return len(raw) / max(len(zlib.compress(raw)), 1)


def split_evenly(words: list[Word], max_words: int) -> list[Line]:
    if len(words) <= max_words:
        return [Line(words)]
    parts = math.ceil(len(words) / max_words)
    size = math.ceil(len(words) / parts)
    return [Line(words[i:i + size]) for i in range(0, len(words), size)]


def transcribe(audio16k: np.ndarray, opts: AsrOptions) -> tuple[Lyrics, str, AsrStats]:
    """audio16k: the isolated vocals, mono float32 at 16 kHz."""
    backend = resolve_backend(opts.backend)
    banned = _suppress_list(opts)
    regions = vocal_regions(audio16k, SR, opts.vad_threshold, opts.vad_min_gap)
    chunks = split_long(audio16k, SR, regions, opts.chunk_seconds)
    stats = AsrStats(chunks=len(chunks))
    run, model_id = {
        "transformers": (_hf, f"transformers:{opts.model_hf}"),
        "mlx": (_mlx, f"mlx-whisper:{opts.model_mlx}"),
        "faster-whisper": (_faster, f"faster-whisper:{opts.model_faster}"),
    }[backend]
    stats.estimated_timing = backend == "transformers"
    lines: list[Line] = []
    with _lock:
        if backend == "transformers" and chunks and (opts.hf_timestamps
                                                       or opts.hf_force_language):
            caps = hf_capabilities(opts)
            if opts.hf_timestamps and not caps["timestamps"]:
                stats.unsupported_options.append("timestamp mode")
                opts = replace(opts, hf_timestamps=False)
            if opts.hf_force_language and not caps["language"]:
                stats.unsupported_options.append("setting the language")
                opts = replace(opts, hf_force_language=False)
            if stats.unsupported_options:
                log.warning("model lacks decoding options; decoding without them",
                            extra={"fallback": True, "model": opts.model_hf,
                                   "options": stats.unsupported_options})
        for a, b in chunks:
            piece = audio16k[int(a * SR):int(b * SR)]
            segs = run(piece, opts, [])
            text = " ".join(w.text for seg in segs for w in seg)
            if compression_ratio(text) > opts.loop_compression_ratio:
                stats.loop_retries += 1
                segs = run(piece, opts, [], True)
            if banned and _has_banned(segs, banned):
                stats.retried_chunks += 1
                retry = run(piece, opts, banned)
                if _real_words(retry, banned) > _real_words(segs, banned):
                    segs = retry
            segs = [[w for w in seg if w.text and w.text not in banned] for seg in segs]
            if not any(segs):
                stats.empty_chunks.append((round(a, 1), round(b, 1)))
                continue
            words = sum(len(seg) for seg in segs)
            if words / max(b - a, 0.1) > opts.max_words_per_second:
                # Whisper-style models "remember" training text (news, subtitles credits)
                # when given near-silence; no one sings 40 words in a second.
                stats.implausible_chunks.append((round(a, 1), round(b, 1)))
                log.warning("dropped made-up transcription", extra={
                    "fallback": True, "start": round(a, 1), "end": round(b, 1),
                    "words": words, "max_words_per_second": opts.max_words_per_second})
                continue
            for seg in segs:
                shifted = [Word(w.text, round(w.start + a, 3), round(w.end + a, 3))
                           for w in seg]
                if stats.estimated_timing:
                    lines.append(Line(shifted))  # alignment times and splits it
                else:
                    lines.extend(split_evenly(shifted, opts.max_words_per_line))
    log.info("transcription finished", extra={"chunks": stats.chunks,
                                               "retried": stats.retried_chunks,
                                               "loop_retries": stats.loop_retries,
                                               "empty": len(stats.empty_chunks),
                                               "implausible": len(stats.implausible_chunks)})
    return Lyrics([ln for ln in lines if ln.words]), model_id, stats


# backends -------------------------------------------------------------------------------


def _hf_model(opts: AsrOptions):
    import torch
    from transformers import AutoModelForSpeechSeq2Seq, AutoProcessor

    dtype = torch.float16 if opts.device in ("mps", "cuda") else torch.float32
    key = ("hf", opts.model_hf, opts.device)
    if key not in _cache:
        _cache.clear()
        proc = AutoProcessor.from_pretrained(opts.model_hf)
        model = AutoModelForSpeechSeq2Seq.from_pretrained(opts.model_hf, dtype=dtype)
        _cache[key] = (proc, model.to(opts.device).eval())
    return _cache[key]


def hf_capabilities(opts: AsrOptions) -> dict[str, bool]:
    """Which decoding options the model's generation config supports.

    Some fine-tunes (e.g. BuzzASR/persian) ship an old config without Whisper's timestamp
    tokens or language table; transformers then refuses return_timestamps / language.
    """
    _proc, model = _hf_model(opts)
    gc = model.generation_config
    return {"timestamps": getattr(gc, "no_timestamps_token_id", None) is not None,
            "language": bool(getattr(gc, "lang_to_id", None))
            and bool(getattr(gc, "task_to_id", None))}


def _hf(audio: np.ndarray, opts: AsrOptions, banned: list[str],
        anti_repeat: bool = False) -> list[list[Word]]:
    """Hugging Face Whisper-style model. Returns one segment with evenly spread rough times."""
    import torch

    dtype = torch.float16 if opts.device in ("mps", "cuda") else torch.float32
    proc, model = _hf_model(opts)
    feats = proc(audio, sampling_rate=SR, return_tensors="pt").input_features
    kwargs: dict = {
        "num_beams": opts.beam_size,
        "repetition_penalty": opts.loop_repetition_penalty if anti_repeat
        else opts.repetition_penalty,
        "no_repeat_ngram_size": opts.loop_no_repeat_ngram if anti_repeat
        else opts.no_repeat_ngram,
    }
    if opts.hf_force_language:  # needs the same config tables as `task`
        kwargs["language"] = opts.language
        kwargs["task"] = "transcribe"
    if opts.hf_timestamps:
        kwargs["return_timestamps"] = True
    if banned:
        base = list(getattr(model.generation_config, "suppress_tokens", None) or [])
        kwargs["suppress_tokens"] = base + _first_tokens(
            lambda s: proc.tokenizer.encode(s, add_special_tokens=False), banned)
    with torch.inference_mode():
        ids = model.generate(feats.to(opts.device, dtype=dtype), **kwargs)
    text = proc.batch_decode(ids, skip_special_tokens=True)[0]
    tokens = [t for t in (_clean(x) for x in text.split()) if t]
    if not tokens:
        return []
    step = len(audio) / SR / len(tokens)
    return [[Word(t, i * step, (i + 1) * step) for i, t in enumerate(tokens)]]


def _mlx(audio: np.ndarray, opts: AsrOptions, banned: list[str],
         anti_repeat: bool = False) -> list[list[Word]]:
    import mlx_whisper
    from mlx_whisper.tokenizer import get_tokenizer

    decode: dict = {"language": opts.language}
    if banned:
        tok = get_tokenizer(multilingual=True)
        decode["suppress_tokens"] = [-1] + _first_tokens(tok.encode, banned)
    if anti_repeat:  # mlx-whisper has no repetition penalty; sample instead of greedy
        decode["temperature"] = opts.loop_temperature
    result = mlx_whisper.transcribe(
        audio,
        path_or_hf_repo=opts.model_mlx,
        word_timestamps=True,
        condition_on_previous_text=opts.condition_on_previous,
        initial_prompt=opts.initial_prompt or None,
        verbose=None,
        **decode,
    )
    return [[Word(_clean(w["word"]), float(w["start"]), float(w["end"]))
             for w in seg.get("words", [])] for seg in result.get("segments", [])]


def _faster(audio: np.ndarray, opts: AsrOptions, banned: list[str],
            anti_repeat: bool = False) -> list[list[Word]]:
    from faster_whisper import WhisperModel

    device = "cuda" if opts.device == "cuda" else "cpu"  # CTranslate2 has no Apple GPU backend
    key = ("faster", opts.model_faster, opts.compute_type, device)
    if key not in _cache:
        _cache.clear()
        _cache[key] = WhisperModel(opts.model_faster, device=device,
                                   compute_type=opts.compute_type)
    model = _cache[key]
    suppress = [-1]
    if banned:
        enc = model.hf_tokenizer
        suppress += _first_tokens(lambda s: enc.encode(s, add_special_tokens=False).ids, banned)
    segments, _info = model.transcribe(
        audio,
        language=opts.language,
        beam_size=opts.beam_size,
        word_timestamps=True,
        condition_on_previous_text=opts.condition_on_previous,
        initial_prompt=opts.initial_prompt or None,
        suppress_tokens=suppress,
        vad_filter=False,
        repetition_penalty=opts.loop_repetition_penalty if anti_repeat
        else opts.repetition_penalty,
        no_repeat_ngram_size=opts.loop_no_repeat_ngram if anti_repeat else opts.no_repeat_ngram,
    )
    return [[Word(_clean(w.word), w.start, w.end) for w in (seg.words or [])]
            for seg in segments]


def _first_tokens(encode, words: list[str]) -> list[int]:
    """Banning a word's first token (with and without a leading space) blocks the word."""
    ids: set[int] = set()
    for w in words:
        for variant in (w, " " + w):  # "(word" uses the same no-space token after "("
            toks = encode(variant)
            if toks:
                ids.add(toks[0])
    return sorted(ids)
