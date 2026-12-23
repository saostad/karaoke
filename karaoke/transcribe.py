"""Lyrics transcription. Engines:
- transformers (default): a Hugging Face model, one per language (Settings): for Persian a
  Whisper fine-tune, for English Qwen3-ASR. Gives text only; the alignment step times every
  word.
- mlx (Apple Silicon) / faster-whisper: stock Whisper with its own word timestamps.

Strategy for sung Persian (each part fixed a real failure on test songs):
- Only the sung regions of the isolated vocal track are transcribed, in chunks cut at
  breaths. Whisper scores singing as "no speech", so its own speech filter is not used;
  loudness of the vocal stem decides instead, which also stops hallucinations in silence.
- Whisper often answers a sung chunk with "موسیقی" ("music") instead of the lyrics. Chunks
  containing such a word are retried with the 'Words to suppress' banned, and the result
  with more real words is kept.
- Whisper's phrase segments become lyric lines (long ones are split evenly). With the
  transformers engine each passage is one line until alignment splits it at pauses. Models
  that write punctuation also show where the lines end (`phrase_ends`).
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

from . import language
from .device import is_apple_silicon
from .lyrics import Line, Lyrics, Word, bare_word
from .vocals import split_long, vocal_regions

log = logging.getLogger(__name__)
_lock = threading.Lock()
_cache: dict[tuple, object] = {}
SR = 16000
# Model types that take a request (sound and language) instead of Whisper's features.
COHERE, QWEN = "cohere_asr_v2", "qwen3_asr"
MAX_TOKENS = 448  # per passage, as Whisper's own limit; the fastest rap has about 250 in 30 s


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
    phrase_lines: bool = False  # a comma or full stop ends a line of the lyrics
    hf_timestamps: bool = True  # timestamp mode: Whisper-style models stay silent on music
    device: str = "cpu"  # torch device from Settings; faster-whisper uses cuda or cpu


    vowel_confidence: float | None = None
    align_score: float | None = None


def options(s, lang, device: str, *, speech: bool = False) -> AsrOptions:
    """Build song and speech requests from the same transcription settings."""
    return AsrOptions(
        backend=s["asr_backend"], model_hf=language.model(s[lang.asr_model], device),
        model_mlx=s["asr_model_mlx"], model_faster=s["asr_model_faster"],
        compute_type=s["asr_compute_type"],
        language=lang.code, beam_size=s["asr_beam_size"],
        condition_on_previous=s["asr_condition_on_previous"],
        initial_prompt="" if speech else s[lang.prompt],
        suppress_words="" if speech else s[lang.suppress_words],
        max_words_per_line=s["max_words_per_line"],
        vad_threshold=s["vad_threshold"], vad_min_gap=s["vad_min_gap"],
        chunk_seconds=s["asr_chunk_seconds"],
        repetition_penalty=s["asr_repetition_penalty"],
        no_repeat_ngram=s["asr_no_repeat_ngram"],
        loop_compression_ratio=s[lang.loop_ratio],
        loop_repetition_penalty=s["asr_loop_repetition_penalty"],
        loop_no_repeat_ngram=s["asr_loop_no_repeat_ngram"],
        loop_temperature=s["asr_loop_temperature"],
        max_words_per_second=s[lang.max_words_per_second],
        hf_force_language=s["asr_hf_force_language"],
        hf_timestamps=s["asr_hf_timestamps"], phrase_lines=lang.phrase_lines,
        device=device,
        vowel_confidence=(s["asr_vowel_confidence"]
                          if s["asr_persian_vowels"] and lang.code == "fa" else None),
        align_score=s["align_min_score"],
    )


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
    emissions: object | None = field(default=None, repr=False, compare=False)
    singing: tuple | None = field(default=None, repr=False, compare=False)
    vowels: list | None = field(default=None, repr=False, compare=False)
    timed: Lyrics | None = field(default=None, repr=False, compare=False)
    vowel_model: str | None = None
    vowel_marks: int = 0


def resolve_backend(setting: str) -> str:
    if setting == "auto":
        return "transformers"
    if setting == "mlx" and not is_apple_silicon():
        raise RuntimeError("Transcription engine 'mlx' needs an Apple Silicon Mac; "
                           "choose another engine in Settings")
    return setting


_PHRASE_END = re.compile(r"[,.!?;:…،؟؛][\"”')»]*$")  # also Arabic's comma, ? and ;
_FULL_STOP = re.compile(r"[.!?…؟][\"”')»]*$")
MIN_PHRASE = 3  # words; "Hey, light your heart" is one line


def phrase_ends(tokens: list[str]) -> list[bool]:
    """Which words end a line of the lyrics, from the punctuation the model wrote: full stops,
    and commas between phrases of a few words."""
    stops = [bool(_FULL_STOP.search(t)) for t in tokens]
    ends = list(stops)
    begin = 0
    for i, token in enumerate(tokens):
        if not ends[i] and _PHRASE_END.search(token):
            following = next((j for j in range(i + 1, len(tokens))
                              if _PHRASE_END.search(tokens[j])), len(tokens) - 1)
            ends[i] = i + 1 - begin >= MIN_PHRASE and following - i >= MIN_PHRASE
        if ends[i]:
            begin = i + 1
    return ends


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


def transcribe(audio16k: np.ndarray, opts: AsrOptions, *,
               passage_hook=None) -> tuple[Lyrics, str, AsrStats]:
    """audio16k: the isolated vocals, mono float32 at 16 kHz."""
    backend = resolve_backend(opts.backend)
    if (backend == "transformers" and opts.language == "fa"
            and opts.model_hf == "saostad/persian-karaoke-asr"):
        from . import persian_singing

        draft, model, stats = persian_singing.recognize(audio16k, opts)
        if opts.vowel_confidence is not None and draft.lines:
            from . import align, persian_vowels

            if stats.emissions is None or opts.align_score is None:
                raise ValueError("AvazNevis needs acoustic word timing for Persian vowels.")
            timed, _ = align.align(stats.emissions, draft, opts.align_score,
                                        align.PASSAGE_PAD_S)
            stats.vowels = persian_vowels.listen(audio16k, opts.device, opts.chunk_seconds)
            stats.timed = persian_vowels.apply(timed, stats.vowels, opts.vowel_confidence)
            stats.vowel_model = persian_vowels.MODEL
            stats.vowel_marks = persian_vowels.count(stats.timed)
            # Preserve the passage boundaries used by the lyrics correction stage.
            for original, marked in zip(draft.lines, stats.timed.lines, strict=True):
                for word, heard in zip(original.words, marked.words, strict=True):
                    word.text = heard.text
        return draft, model, stats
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
            if passage_hook is None:
                segs = run(piece, opts, [])
            else:
                # A singing model can read encoder states without a second forward pass.
                with passage_hook(opts, piece):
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
                shifted = [Word(w.text, round(w.start + a, 3), round(w.end + a, 3), w.line_end)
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
    return load_model(opts.model_hf, opts.device)


def load_model(model_id: str, device: str):
    """(processor, model), kept in memory. The word timing uses it too, for models that can do
    both, so that they are loaded once."""
    import torch
    from transformers import (
        AutoConfig,
        AutoModelForSpeechSeq2Seq,
        AutoProcessor,
        Qwen3ASRForConditionalGeneration,
    )

    key = ("hf", model_id, device)
    if key not in _cache:
        _cache.clear()
        proc = AutoProcessor.from_pretrained(model_id)
        model_type = AutoConfig.from_pretrained(model_id).model_type
        # The newer models are made for bfloat16; as float16 their numbers can get too large.
        # Most processors are slow with both.
        gpu = torch.bfloat16 if model_type in (COHERE, QWEN) else torch.float16
        dtype = gpu if device in ("mps", "cuda") else torch.float32
        kind = (Qwen3ASRForConditionalGeneration if model_type == QWEN
                else AutoModelForSpeechSeq2Seq)
        model = kind.from_pretrained(model_id, dtype=dtype)
        _cache[key] = (proc, model.to(device).eval())
    return _cache[key]


def hf_capabilities(opts: AsrOptions) -> dict[str, bool]:
    """Which decoding options the model's generation config supports.

    Some fine-tunes (e.g. BuzzASR/persian) ship an old config without Whisper's timestamp
    tokens or language table; transformers then refuses return_timestamps / language.
    """
    _proc, model = _hf_model(opts)
    if model.config.model_type in (COHERE, QWEN):  # they need no timestamps to hear singing
        return {"timestamps": True, "language": True}
    gc = model.generation_config
    return {"timestamps": getattr(gc, "no_timestamps_token_id", None) is not None,
            "language": bool(getattr(gc, "lang_to_id", None))
            and bool(getattr(gc, "task_to_id", None))}


def _hf(audio: np.ndarray, opts: AsrOptions, banned: list[str],
        anti_repeat: bool = False) -> list[list[Word]]:
    """A Hugging Face model. Returns one segment with evenly spread rough times."""
    import torch

    proc, model = _hf_model(opts)
    kind = model.config.model_type
    kwargs: dict = {
        "num_beams": opts.beam_size,
        "repetition_penalty": opts.loop_repetition_penalty if anti_repeat
        else opts.repetition_penalty,
        "no_repeat_ngram_size": opts.loop_no_repeat_ngram if anti_repeat
        else opts.no_repeat_ngram,
    }
    if kind in (COHERE, QWEN):
        asked = proc.apply_transcription_request(
            audio=audio, language=opts.language if opts.hf_force_language else None)
        kwargs["do_sample"] = False
        if kind == QWEN:  # Cohere's has its own limit
            kwargs["max_new_tokens"] = MAX_TOKENS
    elif opts.hf_force_language:  # needs the same config tables as `task`
        kwargs["language"] = opts.language
        kwargs["task"] = "transcribe"
    if opts.hf_timestamps and kind not in (COHERE, QWEN):
        kwargs["return_timestamps"] = True
    if banned:
        base = list(getattr(model.generation_config, "suppress_tokens", None) or [])
        kwargs["suppress_tokens"] = base + _first_tokens(
            lambda s: proc.tokenizer.encode(s, add_special_tokens=False), banned)
    with torch.inference_mode():
        if kind == QWEN:
            asked = asked.to(opts.device, model.dtype)
            ids = model.generate(**asked, **kwargs)[:, asked["input_ids"].shape[1]:]
            text = proc.decode(ids, return_format="transcription_only")[0]
        elif kind == COHERE:
            asked = asked.to(opts.device, dtype=model.dtype)
            ids = model.generate(**asked, **kwargs)
            text = proc.decode(ids, skip_special_tokens=True,
                               audio_chunk_index=asked["audio_chunk_index"])[0]
        else:
            feats = proc(audio, sampling_rate=SR, return_tensors="pt").input_features
            ids = model.generate(feats.to(opts.device, dtype=model.dtype), **kwargs)
            text = proc.batch_decode(ids, skip_special_tokens=True)[0]
    return _spread(text, len(audio) / SR, opts.phrase_lines)


def _spread(text: str, seconds: float, phrase_lines: bool) -> list[list[Word]]:
    """The words of a passage, evenly over its length; the aligner finds their real times."""
    raw = text.split()
    ends = phrase_ends(raw) if phrase_lines else [False] * len(raw)
    tokens = [(w, end) for w, end in zip(map(bare_word, raw), ends, strict=True) if w]
    if not tokens:
        return []
    step = seconds / len(tokens)
    return [[Word(w, i * step, (i + 1) * step, end) for i, (w, end) in enumerate(tokens)]]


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
    return [[Word(bare_word(w["word"]), float(w["start"]), float(w["end"]))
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
    return [[Word(bare_word(w.word), w.start, w.end) for w in (seg.words or [])]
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
