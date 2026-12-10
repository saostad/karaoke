"""CTC forced alignment of lyric text against isolated vocals.

A CTC model gives per-frame log-probabilities of characters (wav2vec2) or pieces of words
(Cohere Transcribe); a Viterbi pass finds the most likely monotonic path through the lyrics,
which yields word start/end times. Cohere's model also scores where words start and end, every
10 ms, and `_sharpen` moves the times to the best places nearby.

Two modes:
- windowed: lines already have rough times (Whisper, .lrc); each line is aligned inside a
  window around its rough time, so a bad line cannot drag the whole song off.
- global: plain-text lyrics with no times; the whole song is aligned in one pass.
"""

from __future__ import annotations

import logging
import threading
import unicodedata
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

import numpy as np

from . import transcribe
from .lyrics import Line, Lyrics, Word, normalize_for_alignment
from .vocals import split_long

log = logging.getLogger(__name__)

_lock = threading.Lock()
_cache: dict[tuple, tuple] = {}
SR = 16000
NEG = -1e9
WINDOW_PAD_S = 1.5  # search margin around a line's rough time (algorithmic constant)
PASSAGE_PAD_S = 0.3  # the same around a passage that the speech model wrote down as a whole
MAX_COHERE_S = 30  # longer pieces would be cut again by the model's own rules
FILL_GAP_S = 0.6  # gaps shorter than this are filled so the highlight flows into next word


@dataclass
class Edges:
    """How likely a word starts and ends at each moment, and how far to look for that."""

    scores: np.ndarray  # (frames + 1, 2) log-probabilities of a start and an end
    frame_sec: float
    window: int  # frames around the rough time
    penalty: float  # per frame away from it
    shortest: int  # frames of a word


@dataclass
class Emissions:
    logprobs: np.ndarray  # (frames, vocab) float32
    frame_sec: float
    vocab: dict[str, int]
    blank_id: int
    delim_id: int | None
    model_id: str
    encode: Callable[[str], list[int]] | None = None  # word -> pieces; None: letter by letter
    edges: Edges | None = None

    @property
    def transcribes(self) -> bool:
        """Whether the model can write down what it hears, and so judge whether a text was sung.
        Cohere's only places words: its scores for right and wrong lyrics are alike."""
        return self.edges is None

    def tokens(self, word: str) -> list[int]:
        return self.encode(word) if self.encode else word_tokens(word, self.vocab)


@dataclass
class AlignStats:
    aligned_lines: int = 0
    kept_lines: list[int] = field(default_factory=list)  # lines that kept their rough timing
    mean_score: float | None = None


def _load(model_id: str, device: str):
    key = (model_id, device)
    if key not in _cache:
        from transformers import AutoFeatureExtractor, AutoModelForCTC, AutoTokenizer

        _cache.clear()
        # Not AutoProcessor: for models that come with a list of likely sentences it needs
        # libraries to use that, which timing known words doesn't.
        extractor = AutoFeatureExtractor.from_pretrained(model_id)
        tokenizer = AutoTokenizer.from_pretrained(model_id)
        model = AutoModelForCTC.from_pretrained(model_id).to(device).eval()
        _cache[key] = (extractor, tokenizer, model)
    return _cache[key]


def compute_emissions(audio16k: np.ndarray, model_id: str, device: str,
                      chunk_seconds: int) -> Emissions:
    import torch
    from transformers import AutoConfig

    if AutoConfig.from_pretrained(model_id).model_type == transcribe.COHERE:
        return _cohere_emissions(audio16k, model_id, device, chunk_seconds)
    with _lock:
        extractor, tok, model = _load(model_id, device)
        chunk = int(chunk_seconds * 16000)
        outs = []
        with torch.inference_mode():
            for start in range(0, len(audio16k), chunk):
                piece = audio16k[start:start + chunk]
                if len(piece) < 400:  # shorter than one conv receptive field
                    break
                inputs = extractor(piece, sampling_rate=16000, return_tensors="pt")
                # "input_values" (wav2vec2: the samples) or "input_features" (w2v-BERT)
                logits = model(inputs[extractor.model_input_names[0]].to(device)).logits[0]
                outs.append(torch.log_softmax(logits.float(), dim=-1).cpu().numpy())
    logprobs = np.concatenate(outs, axis=0)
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


def _cohere_emissions(audio16k: np.ndarray, model_id: str, device: str,
                      chunk_seconds: int) -> Emissions:
    import torch

    proc, model = transcribe.load_model(model_id, device)
    heads = model.config.alignment_head_config
    layers = [heads.word_timestamp_layer + 1, heads.word_boundary_layer + 1]
    hop, per_frame = proc.feature_extractor.hop_length, proc.subsampling_factor
    # Cut at breaths: a word that is cut in two is hard to recognize.
    longest = min(chunk_seconds, MAX_COHERE_S)
    cuts = [round(a * SR / hop / per_frame) * hop * per_frame
            for a, _ in split_long(audio16k, SR, [(0.0, len(audio16k) / SR)], longest)]
    frames, edges = [], []
    with transcribe._lock, torch.inference_mode():
        for start, stop in zip(cuts, [*cuts[1:], len(audio16k)], strict=True):
            piece = audio16k[start:stop]
            if len(piece) < hop * per_frame:
                break
            asked = proc.apply_transcription_request(audio=piece, language=None)
            asked = asked.to(device, dtype=model.dtype)
            features, mask = asked["input_features"], asked["attention_mask"]
            heard = model.model.encoder(features, attention_mask=mask,
                                        output_hidden_states=layers)
            logits = model.get_alignment_logits(heard, features, mask)
            used = min(len(piece) // hop, features.shape[1])
            frames.append(torch.log_softmax(
                logits.word_timestamp_logits[0, :-(-used // per_frame)].float(), -1).cpu())
            edges.append(torch.nn.functional.logsigmoid(
                logits.word_boundary_logits[0, :used].float()).cpu())
    tok = proc.alignment_tokenizer
    blank = tok.convert_tokens_to_ids(proc.word_start_token)

    def encode(word: str) -> list[int]:
        plain = unicodedata.normalize("NFKC", word.replace("’", "'")).casefold()
        return [i for i in tok.encode(plain, add_special_tokens=False) if i != blank]

    scores = torch.cat(edges).numpy()
    return Emissions(
        logprobs=torch.cat(frames).numpy(), frame_sec=hop * per_frame / SR,
        vocab=tok.get_vocab(), blank_id=blank, delim_id=None, model_id=model_id, encode=encode,
        edges=Edges(np.concatenate([scores, scores[-1:]]), hop / SR,
                    proc.word_boundary_window_frames, proc.word_boundary_penalty,
                    proc.word_boundary_min_duration_frames))


def word_tokens(word: str, vocab: dict[str, int]) -> list[int]:
    out = []
    for ch in word:
        if ch in vocab:
            out.append(vocab[ch])
            continue
        for form in _other_forms(ch):
            if found := [vocab[c] for c in form if c in vocab]:
                out.extend(found)
                break
    return out


def _other_forms(ch: str) -> Iterator[str]:
    """Ways to write a letter that a model may know instead: simpler Persian letters, the other
    case, no accent (é → e), a straight apostrophe."""
    yield normalize_for_alignment(ch)
    yield ch.lower()
    yield ch.upper()
    plain = unicodedata.normalize("NFD", ch)[0]
    yield plain.lower()
    yield plain.upper()
    yield "'" if ch in "’‘`´" else ""


def viterbi(em: np.ndarray, tokens: list[int], blank: int) -> list[tuple[int, int]] | None:
    """Return (first_frame, last_frame) for each token, or None if it cannot fit.

    The states are the tokens with a blank before, between and after them. Blanks may be
    skipped, except between two equal tokens: as one, they would be heard once ("ooh ooh").
    """
    T, N = em.shape[0], len(tokens)
    if N == 0 or T < N + sum(a == b for a, b in zip(tokens, tokens[1:], strict=False)):
        return None
    states = np.full(2 * N + 1, blank)
    states[1::2] = tokens
    skip = np.zeros(len(states), dtype=bool)  # may come from two states before
    skip[3::2] = states[3::2] != states[1:-2:2]
    heard = em[:, states]
    score = np.full(len(states), NEG, dtype=np.float64)
    score[:2] = heard[0, :2]
    back = np.zeros((T, len(states)), dtype=np.int8)  # how many states before
    for t in range(1, T):
        came = np.full((3, len(states)), NEG)
        came[0] = score
        came[1, 1:] = score[:-1]
        came[2, 2:] = np.where(skip[2:], score[:-2], NEG)
        back[t] = came.argmax(axis=0)
        score = came.max(axis=0) + heard[t]
    at = len(states) - 1 if score[-1] >= score[-2] else len(states) - 2
    if score[at] <= NEG / 2:
        return None
    spans = [[-1, -1] for _ in range(N)]
    for t in range(T - 1, -1, -1):
        if at % 2:
            span = spans[at // 2]
            span[0] = t
            span[1] = max(span[1], t)
        at -= int(back[t, at])
    return [(a, b) for a, b in spans]


def _align_words(em: Emissions, words: list[Word], t0: int, t1: int
                 ) -> tuple[list[tuple[float, float] | None], float] | None:
    """Align words inside frames [t0, t1). Returns per-word times (None = no tokens) + score."""
    seq: list[int] = []
    owners: list[int] = []  # word index per token; -1 for delimiters
    for i, w in enumerate(words):
        toks = em.tokens(w.text)
        if toks and seq and em.delim_id is not None:
            seq.append(em.delim_id)
            owners.append(-1)
        seq.extend(toks)
        owners.extend([i] * len(toks))
    window, frame_sec = em.logprobs[t0:t1], em.frame_sec
    begin, end = t0 * frame_sec, t1 * frame_sec
    spans = viterbi(window, seq, em.blank_id)
    if spans is None:  # fast singing can have more tokens than frames: cut each in two
        window, frame_sec = window.repeat(2, axis=0), frame_sec / 2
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
        start, stop = begin + a * frame_sec, begin + (b + 1) * frame_sec
        cur = times[i]
        times[i] = (start, stop) if cur is None else (min(cur[0], start), max(cur[1], stop))
    if em.edges is not None:
        times = _sharpen(em.edges, times, begin, end)
    return times, float(np.mean(scores)) if scores else float("-inf")


def _sharpen(edges: Edges, times: list[tuple[float, float] | None], begin: float, end: float
             ) -> list[tuple[float, float] | None]:
    """Move every start and end to where the model is surest of one, near its rough time and in
    the order of the words. If they don't fit (very fast words), the rough times stay."""
    known = [i for i, t in enumerate(times) if t is not None]
    rough = [x / edges.frame_sec for i in known for x in times[i]]
    first, last = round(begin / edges.frame_sec), round(end / edges.frame_sec)
    last = min(last, len(edges.scores) - 1)
    steps: list[tuple[int, np.ndarray]] = []  # per start or end: first place, best place before
    before: np.ndarray | None = None  # best total up to each place from `low_before`
    low_before = 0
    for k, at in enumerate(rough):
        low = max(first, int(np.floor(at - edges.window)))
        high = min(last, int(np.ceil(at + edges.window)))
        if low > high:
            return times
        places = np.arange(low, high + 1)
        total = edges.scores[low:high + 1, k % 2] - edges.penalty * np.abs(places - at)
        came = np.zeros(len(places), dtype=int)
        if before is not None:
            apart = edges.shortest if k % 2 else 0
            reach = np.minimum(places - apart - low_before, len(before) - 1)
            best = np.maximum.accumulate(before)
            where = np.maximum.accumulate(np.where(before >= best, np.arange(len(before)), 0))
            came = where[np.maximum(reach, 0)]
            total = np.where(reach >= 0, total + best[np.maximum(reach, 0)], NEG)
        if total.max() <= NEG / 2:
            return times
        steps.append((low, came))
        before, low_before = total, low
    if not steps:
        return times
    at = int(before.argmax())
    path = []
    for low, came in reversed(steps):
        path.append((low + at) * edges.frame_sec)
        at = int(came[at])
    path.reverse()
    out = list(times)
    for n, i in enumerate(known):
        out[i] = (path[2 * n], path[2 * n + 1])
    return out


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
    text = [t for w in line.words for t in em.tokens(w.text)]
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


def align(em: Emissions, lyrics: Lyrics, min_score: float, pad: float = WINDOW_PAD_S
          ) -> tuple[Lyrics, AlignStats]:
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
            out_lines.append(Line([Word(w.text, *next(filled), w.line_end) for w in ln.words]))
        stats.aligned_lines = len(out_lines)
        stats.mean_score = score
        _smooth(out_lines)
        return Lyrics(out_lines), stats

    prev_end = 0.0
    for idx, ln in enumerate(lyrics.lines):
        start = max(prev_end, (ln.start or 0) - pad)
        end = (ln.end or start) + pad
        t0 = int(start / em.frame_sec)
        t1 = min(total_frames, int(end / em.frame_sec) + 1)
        res = _align_words(em, ln.words, t0, t1) if t1 > t0 else None
        if res is None or (em.transcribes and res[1] < min_score):
            stats.kept_lines.append(idx)
            new = Line([Word(w.text, w.start, w.end, w.line_end) for w in ln.words])
        else:
            times, score = res
            scores.append(score)
            new = Line([Word(w.text, a, b, w.line_end)
                        for w, (a, b) in zip(ln.words, _fill(times), strict=True)])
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
