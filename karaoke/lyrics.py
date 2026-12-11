"""Typed lyrics model, normalization, and parsing of user-supplied lyric files.

The lyrics draft is the seam between AI steps (Whisper, alignment, an external agent) and
storage: every producer builds a `Lyrics` and hands it to `service.save_lyrics`.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

# Persian text normalization -------------------------------------------------------------

_CHAR_MAP = str.maketrans({
    "ي": "ی", "ى": "ی", "ئ": "ی", "ك": "ک", "ة": "ه", "ۀ": "ه", "ؤ": "و",
    "أ": "ا", "إ": "ا", "ٱ": "ا",
    "۰": "0", "۱": "1", "۲": "2", "۳": "3", "۴": "4",
    "۵": "5", "۶": "6", "۷": "7", "۸": "8", "۹": "9",
})
# Harakat, tatweel, and other marks that alignment models do not have in their vocabulary.
_DIACRITICS = re.compile(r"[ً-ٰٟـۖ-ۭ]")


def normalize_for_alignment(text: str) -> str:
    """Lower-variance form of a word used only to look up alignment tokens."""
    text = _DIACRITICS.sub("", text).translate(_CHAR_MAP)
    text = text.replace("‌", "").replace("‍", "")  # ZWNJ/ZWJ
    return text


_PUNCT = "،,.!?¡¿؟«»\"'…:;()[]“”‘’"
_LATIN = re.compile(r"[A-Za-zÀ-ɏ]")


def bare_word(text: str) -> str:
    """A word without the punctuation around it. The apostrophes of 'cause and lovin' stay."""
    text = text.strip()
    bare = text.strip(_PUNCT)
    if not bare or not _LATIN.match(bare):
        return bare
    at = text.index(bare)
    before, after = text[:at][-1:] in "'’" and at > 0, text[at + len(bare):][:1] in ("'", "’")
    if before != after:  # both: 'quoted'
        bare = f"{"'" * before}{bare}{"'" * after}"
    return bare.replace("’", "'")


# Data model -----------------------------------------------------------------------------


@dataclass
class Word:
    text: str
    start: float | None = None
    end: float | None = None
    line_end: bool = False  # the song's lyrics end a line here (a hint for split_for_display)


@dataclass
class Line:
    words: list[Word] = field(default_factory=list)

    @property
    def start(self) -> float | None:
        return next((w.start for w in self.words if w.start is not None), None)

    @property
    def end(self) -> float | None:
        return next((w.end for w in reversed(self.words) if w.end is not None), None)

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)


@dataclass
class Lyrics:
    lines: list[Line] = field(default_factory=list)

    @property
    def timed(self) -> bool:
        return bool(self.lines) and all(
            w.start is not None and w.end is not None for ln in self.lines for w in ln.words
        )

    def plain_text(self) -> str:
        return "\n".join(ln.text for ln in self.lines)

    def to_dict(self) -> dict[str, Any]:
        return {
            "lines": [
                {"start": ln.start, "end": ln.end, "words": [_word_dict(w) for w in ln.words]}
                for ln in self.lines
            ]
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Lyrics:
        """Parse and validate a lyrics payload (from storage, the UI, or an agent)."""
        if not isinstance(data, dict) or not isinstance(data.get("lines"), list):
            raise ValueError("lyrics must be an object with a 'lines' list")
        lines: list[Line] = []
        for i, raw_line in enumerate(data["lines"]):
            if not isinstance(raw_line, dict) or not isinstance(raw_line.get("words"), list):
                raise ValueError(f"line {i}: must have a 'words' list")
            words: list[Word] = []
            for j, raw in enumerate(raw_line["words"]):
                if not isinstance(raw, dict) or not str(raw.get("text", "")).strip():
                    raise ValueError(f"line {i} word {j}: 'text' is required")
                start, end = raw.get("start"), raw.get("end")
                for name, v in (("start", start), ("end", end)):
                    if v is not None and (not isinstance(v, (int, float)) or v < 0):
                        raise ValueError(f"line {i} word {j}: '{name}' must be a number ≥ 0")
                if start is not None and end is not None and end < start:
                    raise ValueError(f"line {i} word {j}: end is before start")
                words.append(Word(str(raw["text"]).strip(),
                                  None if start is None else float(start),
                                  None if end is None else float(end),
                                  bool(raw.get("line_end"))))
            if words:
                lines.append(Line(words))
        return cls(lines)


def _word_dict(w: Word) -> dict[str, Any]:
    d = asdict(w)
    if not w.line_end:
        del d["line_end"]
    return d


# Builders -------------------------------------------------------------------------------


def from_plain_text(text: str) -> Lyrics:
    """One lyric line per non-empty text line; no timing yet."""
    lines = []
    for raw in text.splitlines():
        words = [Word(w) for w in raw.split()]
        if words:
            lines.append(Line(words))
    return Lyrics(lines)


_LRC_TIME = re.compile(r"\[(\d+):(\d+(?:[.:]\d+)?)\]")


def from_lrc(text: str) -> Lyrics:
    """Parse an .lrc file. Words inside a line get evenly spread times until aligned."""
    entries: list[tuple[float, str]] = []
    for raw in text.splitlines():
        stamps = _LRC_TIME.findall(raw)
        body = _LRC_TIME.sub("", raw).strip()
        if not stamps or not body:
            continue
        for mm, ss in stamps:
            entries.append((int(mm) * 60 + float(ss.replace(":", ".")), body))
    entries.sort(key=lambda e: e[0])
    lines: list[Line] = []
    for idx, (start, body) in enumerate(entries):
        end = entries[idx + 1][0] if idx + 1 < len(entries) else start + 4.0
        end = min(end, start + 8.0)
        tokens = body.split()
        step = (end - start) / len(tokens)
        lines.append(Line([Word(t, round(start + k * step, 3), round(start + (k + 1) * step, 3))
                           for k, t in enumerate(tokens)]))
    return Lyrics(lines)


def split_into_lines(words: list[Word], max_words: int, gap_seconds: float = 0.8) -> list[Line]:
    """Group a flat word stream into display lines (break on long pauses or length)."""
    lines: list[Line] = []
    current: list[Word] = []
    for w in words:
        if current:
            prev = current[-1]
            gap = (w.start or 0) - (prev.end or 0)
            if len(current) >= max_words or (
                prev.end is not None and w.start is not None and gap > gap_seconds
            ):
                lines.append(Line(current))
                current = []
        current.append(w)
    if current:
        lines.append(Line(current))
    return lines


def split_for_display(lines: list[Line], max_words: int, balance_weight: float) -> list[Line]:
    """Passages as lines for the screen: the song's own lines where they are known
    (Word.line_end), and lines longer than max_words split at the singer's pauses."""
    own: list[Line] = []
    for ln in lines:
        current: list[Word] = []
        for w in ln.words:
            current.append(Word(w.text, w.start, w.end))
            if w.line_end:
                own.append(Line(current))
                current = []
        if current:
            own.append(Line(current))
    return resplit_at_pauses(own, max_words, balance_weight)


def resplit_at_pauses(lines: list[Line], max_words: int, balance_weight: float = 0.08,
                      min_words: int = 3) -> list[Line]:
    """Split lines longer than max_words at a long pause, preferring even halves.

    Each candidate split scores (pause in seconds) - balance_weight * (words off-centre).
    """
    out: list[Line] = []
    stack = list(reversed(lines))
    while stack:
        ln = stack.pop()
        words = ln.words
        if len(words) <= max_words or len(words) < 2 * min_words:
            out.append(ln)
            continue
        best, best_gap = len(words) // 2, -1.0
        for i in range(min_words, len(words) - min_words + 1):
            a, b = words[i - 1], words[i]
            gap = (b.start or 0) - (a.end or 0)
            score = gap - abs(i - len(words) / 2) * balance_weight
            if score > best_gap:
                best, best_gap = i, score
        stack.append(Line(words[best:]))
        stack.append(Line(words[:best]))
    return out
