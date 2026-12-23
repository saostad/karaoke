"""Attach short vowels heard in the recording, preserving spelling and timestamps."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from functools import lru_cache
from itertools import groupby
from pathlib import Path

import numpy as np

from .lyrics import Line, Lyrics, normalize_for_alignment

# Repr1 symbols are checkpoint-specific. Upgrade the vocabulary and weights together.
MODEL = "Reza2kn/AvaSanj-v1"
REVISION = "2276dcaf1a56e2f9e9713539baa9d95a7d8300f9"
SR = 16000
MARKS = {"a": "َ", "e": "ِ", "o": "ُ"}
SOUNDS = {
    "ب": "b",
    "پ": "p",
    "ت": "t",
    "ث": "s",
    "ج": "j",
    "چ": "C",
    "ح": "h",
    "خ": "x",
    "د": "d",
    "ذ": "z",
    "ر": "r",
    "ز": "z",
    "ژ": "Z",
    "س": "s",
    "ش": "S",
    "ص": "s",
    "ض": "z",
    "ط": "t",
    "ظ": "z",
    "ع": "Q",
    "غ": "qQ",
    "ف": "f",
    "ق": "qQ",
    "ک": "k",
    "گ": "g",
    "ل": "l",
    "م": "m",
    "ن": "n",
    "و": "vuo",
    "ه": "h",
    "ی": "iy",
    "آ": "A",
    "ا": "A",
    "ء": "Q",
}


@dataclass(frozen=True)
class Phone:
    symbol: str
    time: float
    confidence: float


@lru_cache(maxsize=1)
def load(device: str):
    from huggingface_hub import snapshot_download
    from transformers import Wav2Vec2ForCTC

    folder = Path(
        snapshot_download(
            MODEL,
            revision=REVISION,
            allow_patterns=["config.json", "model.safetensors", "vocabulary.json"],
        )
    )
    vocab = json.loads((folder / "vocabulary.json").read_bytes())
    net = Wav2Vec2ForCTC.from_pretrained(folder, local_files_only=True, use_safetensors=True)
    if (
        set(vocab.values()) != set(range(net.config.vocab_size))
        or vocab["<blank>"] != net.config.pad_token_id
    ):
        raise ValueError("AvaSanj vocabulary and weights differ.")
    return net.to(device).eval(), {v: k for k, v in vocab.items()}


def listen(wave: np.ndarray, device: str, seconds: float) -> list[Phone]:
    """Decode the acoustic model independently of the transcript and TTS dictionary."""
    import torch

    net, vocab = load(device)
    chunk = round(seconds * SR)
    field = 1
    for stride, width in reversed(
        list(zip(net.config.conv_stride, net.config.conv_kernel, strict=True))
    ):
        field = (field - 1) * stride + width
    result = []
    with torch.inference_mode():
        for start in range(0, len(wave), chunk):
            audio = wave[start : start + chunk]
            if len(audio) < field:
                audio = np.pad(audio, (0, field - len(audio)))
            x = torch.as_tensor(audio, dtype=torch.float32, device=device)
            x = (x - x.mean()) / (x.var(unbiased=False) + torch.finfo(x.dtype).eps).sqrt()
            probs = net(x[None, :]).logits[0].float().softmax(-1).cpu().numpy()
            if not np.isfinite(probs).all():
                raise ValueError("Invalid AvaSanj predictions.")
            for token, frames in groupby(enumerate(probs.argmax(-1)), key=lambda pair: pair[1]):
                if token == net.config.pad_token_id:
                    continue
                best = max((i for i, _ in frames), key=lambda i: probs[i, token])
                at = (start + (best + 0.5) * len(audio) / len(probs)) / SR
                result.append(Phone(vocab[token], at, float(probs[best, token])))
    return result


def project(word: str, units: list[Phone], confidence: float) -> str:
    """Only annotate when the entire word can be explained by this phone sequence."""
    if not units or any(c in "َُِّْ" for c in word):
        return word
    letters = [(i, normalize_for_alignment(c)) for i, c in enumerate(word) if c.isalpha()]
    if not letters or any(c not in SOUNDS for _, c in letters):
        return word
    phones = "".join(p.symbol for p in units)

    @lru_cache(None)
    def match(i, j):
        if i == len(letters):
            return () if j == len(phones) else None
        pos, char = letters[i]
        base = SOUNDS[char]
        if i == 0 and char in "اعآ":
            base += "aeo"
            if phones[j : j + 1] == "Q":
                j += 1
        if char == "ه" and i == len(letters) - 1:
            base += "e"
        if i == 0 and char == "ا" and phones[j : j + 1] in ("i", "u"):
            return match(i + 1, j)
        if j >= len(phones) or phones[j] not in base:
            return None
        # Match a written vowel first. An acoustic short vowel with no separate
        # letter belongs on the preceding consonant (or initial alef).
        tail = match(i + 1, j + 1)
        mark = None
        if tail is not None and i == 0 and char in "اع" and phones[j] in MARKS:
            mark = j
        elif tail is None and phones[j] not in "aAeoiu" and j + 1 < len(phones):
            if phones[j + 1] in MARKS:
                mark = j + 1
                tail = match(i + 1, j + 2)
        if tail is None:
            return None
        if mark is not None and units[mark].confidence >= confidence:
            return ((pos, MARKS[phones[mark]]), *tail)
        return tail

    marks = dict(match(0, 0) or ())
    return "".join(c + marks.get(i, "") for i, c in enumerate(word))


def apply(lyrics: Lyrics, units: list[Phone], confidence: float) -> Lyrics:
    """Keep each vowel at its acoustic word, including repeated words and rests."""
    words = [w for line in lyrics.lines for w in line.words]
    readings = []
    for blank, group in groupby(units, key=lambda p: p.symbol == " "):
        if not blank:
            readings.append(list(group))
    # Speech often has no acoustic space. Split only when both complete words
    # match the phones either side of the independently measured text boundary.
    split = []
    boundary = 0
    for part in readings:
        while boundary + 1 < len(words):
            left, right = words[boundary : boundary + 2]
            if left.end is None or right.start is None or left.end <= part[0].time:
                boundary += 1
                continue
            if right.start > part[-1].time:
                break
            at = (left.end + right.start) / 2
            cut = sum(p.time < at for p in part)
            if (
                project(left.text, part[:cut], confidence) != left.text
                and project(right.text, part[cut:], confidence) != right.text
            ):
                split.append(part[:cut])
                part = part[cut:]
            boundary += 1
        split.append(part)
    readings = split
    start = 0
    out = []
    for word in words:
        if word.start is None or word.end is None:
            out.append(word)
            continue
        while start < len(readings) and readings[start][-1].time < word.start:
            start += 1
        candidates = []
        for i in range(start, len(readings)):
            if readings[i][0].time >= word.end:
                break
            part = readings[i]
            marked = project(word.text, part, confidence)
            if marked != word.text:
                center = (part[0].time + part[-1].time) / 2
                candidates.append((abs(center - (word.start + word.end) / 2), i, marked))
        if candidates:
            _, idx, marked = min(candidates)
            out.append(replace(word, text=marked))
            start = idx + 1
        else:
            out.append(word)
    it = iter(out)
    return Lyrics([Line([next(it) for _ in line.words]) for line in lyrics.lines])


def count(lyrics: Lyrics) -> int:
    return sum(c in MARKS.values() for c in lyrics.plain_text())


def unmark(lyrics: Lyrics) -> Lyrics:
    strip = str.maketrans("", "", "".join(MARKS.values()))
    return Lyrics(
        [Line([replace(w, text=w.text.translate(strip)) for w in ln.words]) for ln in lyrics.lines]
    )
