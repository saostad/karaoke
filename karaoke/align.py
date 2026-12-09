"""CTC forced alignment of lyric text against isolated vocals.

A wav2vec2 CTC model gives per-frame character log-probabilities; a Viterbi pass finds the
most likely monotonic path through the lyric characters, which yields word start/end times.

Two modes:
- windowed: lines already have rough times (Whisper, .lrc); each line is aligned inside a
  window around its rough time, so a bad line cannot drag the whole song off.
- global: plain-text lyrics with no times; the whole song is aligned in one pass.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field

import numpy as np

from .lyrics import Line, Lyrics, Word, normalize_for_alignment

log = logging.getLogger(__name__)

_lock = threading.Lock()
_cache: dict[tuple, tuple] = {}
NEG = -1e9
WINDOW_PAD_S = 1.5  # search margin around a line's rough time (algorithmic constant)
FILL_GAP_S = 0.6  # gaps shorter than this are filled so the highlight flows into next word


@dataclass
class Emissions:
    logprobs: np.ndarray  # (frames, vocab) float32
    frame_sec: float
    vocab: dict[str, int]
    blank_id: int
    delim_id: int | None
    model_id: str


@dataclass
class AlignStats:
    aligned_lines: int = 0
    kept_lines: list[int] = field(default_factory=list)  # lines that kept their rough timing
    mean_score: float | None = None


def _load(model_id: str, device: str):
    key = (model_id, device)
    if key not in _cache:
        from transformers import AutoProcessor, Wav2Vec2ForCTC

        _cache.clear()
        processor = AutoProcessor.from_pretrained(model_id)
        model = Wav2Vec2ForCTC.from_pretrained(model_id).to(device).eval()
        _cache[key] = (processor, model)
    return _cache[key]


def compute_emissions(audio16k: np.ndarray, model_id: str, device: str,
                      chunk_seconds: int) -> Emissions:
    import torch

    with _lock:
        processor, model = _load(model_id, device)
        chunk = int(chunk_seconds * 16000)
        outs = []
        with torch.inference_mode():
            for start in range(0, len(audio16k), chunk):
                piece = audio16k[start:start + chunk]
                if len(piece) < 400:  # shorter than one conv receptive field
                    break
                inputs = processor(piece, sampling_rate=16000, return_tensors="pt")
                logits = model(inputs.input_values.to(device)).logits[0]
                outs.append(torch.log_softmax(logits.float(), dim=-1).cpu().numpy())
    logprobs = np.concatenate(outs, axis=0)
    tok = processor.tokenizer
    vocab = tok.get_vocab()
    delim = getattr(tok, "word_delimiter_token", "|")
    return Emissions(
        logprobs=logprobs,
        frame_sec=len(audio16k) / 16000 / max(len(logprobs), 1),
        vocab=vocab,
        blank_id=tok.pad_token_id if tok.pad_token_id is not None else 0,
        delim_id=vocab.get(delim),
        model_id=model_id,
    )


def word_tokens(word: str, vocab: dict[str, int]) -> list[int]:
    out = []
    for ch in word:
        if ch in vocab:
            out.append(vocab[ch])
            continue
        norm = normalize_for_alignment(ch)
        out.extend(vocab[c] for c in norm if c in vocab)
    return out


def viterbi(em: np.ndarray, tokens: list[int], blank: int) -> list[tuple[int, int]] | None:
    """Return (first_frame, last_frame) for each token, or None if it cannot fit.

    State j = number of tokens emitted so far. Per frame we may stay (emit blank, or repeat
    the current token, as CTC collapses repeats) or advance (emit the next token).
    """
    T, N = em.shape[0], len(tokens)
    if N == 0 or T < N:
        return None
    tok_em = em[:, tokens]  # (T, N)
    score = np.full(N + 1, NEG, dtype=np.float64)
    score[0] = 0.0
    choice = np.zeros((T, N + 1), dtype=np.int8)  # 0 blank-stay, 1 repeat-stay, 2 advance
    for t in range(T):
        stay_blank = score + em[t, blank]
        stay_rep = np.full(N + 1, NEG)
        stay_rep[1:] = score[1:] + tok_em[t]
        advance = np.full(N + 1, NEG)
        advance[1:] = score[:-1] + tok_em[t]
        stacked = np.stack([stay_blank, stay_rep, advance])
        best = stacked.argmax(axis=0)
        choice[t] = best
        score = stacked[best, np.arange(N + 1)]
    if score[N] <= NEG / 2:
        return None
    spans: list[list[int]] = [[-1, -1] for _ in range(N)]
    j = N
    for t in range(T - 1, -1, -1):
        c = choice[t, j]
        if c in (1, 2) and j > 0:
            if spans[j - 1][1] < 0:
                spans[j - 1][1] = t
            spans[j - 1][0] = t
        if c == 2:
            j -= 1
    if j != 0:
        return None
    return [(a, b) for a, b in spans]


def _align_words(em: Emissions, words: list[Word], t0: int, t1: int
                 ) -> tuple[list[tuple[float, float] | None], float] | None:
    """Align words inside frames [t0, t1). Returns per-word times (None = no tokens) + score."""
    seq: list[int] = []
    owners: list[int] = []  # word index per token; -1 for delimiters
    for i, w in enumerate(words):
        toks = word_tokens(w.text, em.vocab)
        if toks and seq and em.delim_id is not None:
            seq.append(em.delim_id)
            owners.append(-1)
        seq.extend(toks)
        owners.extend([i] * len(toks))
    window = em.logprobs[t0:t1]
    spans = viterbi(window, seq, em.blank_id)
    if spans is None:
        return None
    times: list[tuple[float, float] | None] = [None] * len(words)
    scores = []
    for k, (a, b) in enumerate(spans):
        scores.append(float(window[a:b + 1, seq[k]].mean()))
        i = owners[k]
        if i < 0:
            continue
        start, end = (t0 + a) * em.frame_sec, (t0 + b + 1) * em.frame_sec
        cur = times[i]
        times[i] = (start, end) if cur is None else (min(cur[0], start), max(cur[1], end))
    return times, float(np.mean(scores)) if scores else float("-inf")


def _edit_distance(a: list[int], b: list[int]) -> int:
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i]
        for j, y in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x != y)))
        prev = cur
    return prev[-1]


def heard_ratio(em: Emissions, line: Line) -> float:
    """How much of the line's text the CTC model hears in the line's time span (0..1).

    The CTC model transcribes the span on its own (greedy decoding) and the two character
    sequences are compared. Text a speech model made up from instrumental bleed scores
    near 0; real sung lyrics score well above that even when some words are misheard.
    """
    text = [t for w in line.words for t in word_tokens(w.text, em.vocab)]
    if not text or line.start is None or line.end is None:
        return 1.0  # nothing comparable (no letters the CTC model knows, or no times)
    t0 = max(0, int(line.start / em.frame_sec))
    t1 = min(em.logprobs.shape[0], int(line.end / em.frame_sec) + 1)
    heard: list[int] = []
    prev = None
    for i in em.logprobs[t0:t1].argmax(axis=1).tolist():
        if i != prev and i not in (em.blank_id, em.delim_id):
            heard.append(i)
        prev = i
    return 1.0 - _edit_distance(text, heard) / max(len(text), len(heard))


def drop_unheard(em: Emissions, lyrics: Lyrics, min_heard: float
                 ) -> tuple[Lyrics, list[tuple[float, str, float]]]:
    """Remove lines the CTC model cannot hear. Returns kept lyrics and (start, text, ratio)."""
    kept: list[Line] = []
    dropped: list[tuple[float, str, float]] = []
    for ln in lyrics.lines:
        ratio = heard_ratio(em, ln)
        if ratio < min_heard:
            dropped.append((round(ln.start or 0.0, 1), ln.text, round(ratio, 2)))
        else:
            kept.append(ln)
    return Lyrics(kept), dropped


def _fill(times: list[tuple[float, float] | None]) -> list[tuple[float, float]]:
    """Interpolate words with no alignable characters (e.g. digits, Latin)."""
    known = [i for i, t in enumerate(times) if t is not None]
    out: list[tuple[float, float]] = []
    for i, t in enumerate(times):
        if t is not None:
            out.append(t)
            continue
        prev = max((k for k in known if k < i), default=None)
        nxt = min((k for k in known if k > i), default=None)
        a = times[prev][1] if prev is not None else (times[nxt][0] - 0.3 if nxt is not None else 0)
        b = times[nxt][0] if nxt is not None else a + 0.3
        out.append((a, max(a, b)))
    return out


def _smooth(lines: list[Line]) -> None:
    words = [w for ln in lines for w in ln.words]
    for a, b in zip(words, words[1:], strict=False):
        if a.end is not None and b.start is not None and 0 <= b.start - a.end < FILL_GAP_S:
            a.end = b.start
    for w in words:
        if w.start is not None:
            w.start = round(w.start, 3)
        if w.end is not None:
            w.end = round(w.end, 3)


def align(em: Emissions, lyrics: Lyrics, min_score: float) -> tuple[Lyrics, AlignStats]:
    """Return re-timed lyrics. Lines that fail or score below min_score keep rough times."""
    stats = AlignStats()
    total_frames = em.logprobs.shape[0]
    out_lines: list[Line] = []
    scores: list[float] = []

    if not lyrics.timed:  # global alignment over the whole song
        words = [w for ln in lyrics.lines for w in ln.words]
        res = _align_words(em, words, 0, total_frames)
        if res is None:
            raise RuntimeError("Lyrics are longer than the vocals can fit; check the lyrics text")
        times, score = res
        filled = iter(_fill(times))
        for ln in lyrics.lines:
            out_lines.append(Line([Word(w.text, *next(filled)) for w in ln.words]))
        stats.aligned_lines = len(out_lines)
        stats.mean_score = score
        _smooth(out_lines)
        return Lyrics(out_lines), stats

    prev_end = 0.0
    for idx, ln in enumerate(lyrics.lines):
        start = max(prev_end, (ln.start or 0) - WINDOW_PAD_S)
        end = (ln.end or start) + WINDOW_PAD_S
        t0 = int(start / em.frame_sec)
        t1 = min(total_frames, int(end / em.frame_sec) + 1)
        res = _align_words(em, ln.words, t0, t1) if t1 > t0 else None
        if res is None or res[1] < min_score:
            stats.kept_lines.append(idx)
            new = Line([Word(w.text, w.start, w.end) for w in ln.words])
        else:
            times, score = res
            scores.append(score)
            new = Line([Word(w.text, a, b) for w, (a, b) in zip(ln.words, _fill(times),
                                                                strict=True)])
            stats.aligned_lines += 1
        for w in new.words:  # never overlap the previous line (kept lines use rough times)
            if w.start is not None and w.start < prev_end:
                w.start = prev_end
            if w.end is not None and w.start is not None and w.end < w.start:
                w.end = w.start
        out_lines.append(new)
        prev_end = new.end or prev_end
    stats.mean_score = float(np.mean(scores)) if scores else None
    _smooth(out_lines)
    return Lyrics(out_lines), stats
