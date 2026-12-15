"""Find songs by what someone remembers: the title, the singer, or words from the lyrics.

Persian songs are listed in Persian letters, in Latin ones, or both, and everyone writes Latin
ones differently (Oghyanoos, Oqyanus, اقیانوس). So words are also compared by how they sound:
`sound` keeps only their consonants, one sign for all the ways to write each.

Nothing here needs the database: `Service.search` gives it the songs.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from .lyrics import normalize_for_alignment

_WORD = re.compile(r"[^\W_]+")
_ARABIC = re.compile(r"[؀-ۿ]")
MIN_INSIDE = 2  # letters typed before they may be in the middle of a word

# The same sound in both alphabets. Vowels, and letters that are often one (و ی ع, v w y),
# have none.
_PERSIAN = {c: to for group, to in {
    "ب": "b", "پ": "p", "تط": "t", "ثسص": "s", "جژ": "j", "چ": "c", "حه": "h", "خ": "x",
    "د": "d", "ذزضظ": "z", "ر": "r", "ش": "$", "ف": "f", "کگغق": "k", "ل": "l",
    "م": "m", "ن": "n"}.items() for c in group}
_LATIN = {"gh": "k", "kh": "x", "sh": "$", "ch": "c", "zh": "j", "ph": "f", "ck": "k",
          "c": "k", "g": "k", "q": "k"} | {c: c for c in "bdfhjklmnprstxz"}
_LATIN_PART = re.compile("|".join(sorted(_LATIN, key=len, reverse=True)))


def plain(text: str) -> str:
    """Letters without accents, capitals and the variants of Persian letters."""
    text = normalize_for_alignment(text).replace("آ", "ا").replace("'", "").replace("’", "")
    return "".join(c for c in unicodedata.normalize("NFD", text)
                   if not unicodedata.combining(c)).casefold()


def words_of(text: str) -> list[str]:
    return _WORD.findall(plain(text))


@lru_cache(maxsize=20_000)
def sound(word: str) -> str:
    """The consonants of a `plain` word. A final h is often not written (Panjere, Panjereh),
    nor is the second of two equal ones (محمد, Mohammad)."""
    if _ARABIC.search(word):
        parts = [_PERSIAN.get(c, "") for c in word]
    else:
        parts = [_LATIN[m] for m in _LATIN_PART.findall(word)]
    out = re.sub(r"(.)\1+", r"\1", "".join(parts))
    return out[:-1] if out.endswith("h") and len(out) > 1 else out


def _sounds_like(typed: str, word: str) -> bool:
    a, b = sound(typed), sound(word)
    if not a:
        return False
    if bool(_ARABIC.search(typed)) == bool(_ARABIC.search(word)):  # spelled differently
        return (len(a) >= 3 and b.startswith(a)) or (len(a) == 2 and a == b)
    return b.startswith(a) if len(a) >= 2 else a == b  # ابی, Ebi


def _rank(typed: str, words: list[str]) -> int | None:
    """How well a typed word fits one of the words: 0 starts it, 1 is inside, 2 sounds alike."""
    if any(w.startswith(typed) for w in words):
        return 0
    if len(typed) >= MIN_INSIDE and any(typed in w for w in words):
        return 1
    return 2 if any(_sounds_like(typed, w) for w in words) else None


@dataclass
class LyricsLine:
    text: str
    plain: str  # " its words"
    after: str  # those of the next line: what was sung together can be on two


@dataclass
class Found:
    id: str
    line: str | None = None  # the line of the lyrics, if it was found there


def search(query: str, songs: list[dict[str, Any]],
           lines_of: Callable[[dict[str, Any]], list[LyricsLine]], lyrics_from: int = 4
           ) -> list[Found]:
    """Songs that fit every word of the query, the best first; equally good ones stay in order.
    lyrics_from: how many letters must be typed before the lyrics are searched (0: never)."""
    typed = words_of(query)
    if not typed:
        return []
    phrase, together = " " + " ".join(typed), "".join(typed)
    ranked: list[tuple[int, Found]] = []
    for song in songs:
        title = words_of(song["title"])
        ranks = [_rank(t, title + words_of(song["artist"] or "")) for t in typed]
        if None not in ranks:
            ranked.append((max(ranks), Found(song["id"])))
        elif len(typed) > 1 and together in "".join(title):  # "do panjere" for "Dopanjereh"
            ranked.append((1, Found(song["id"])))
        elif lyrics_from and len(together) >= lyrics_from:
            line = next((ln.text for ln in lines_of(song)
                         if 0 <= (ln.plain + ln.after).find(phrase) < len(ln.plain)), None)
            if line is not None:
                ranked.append((3, Found(song["id"], line)))
    return [found for _, found in sorted(ranked, key=lambda x: x[0])]


def singers(query: str, choices: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The singers ({name, count, ...}) whose name fits every word typed, in either alphabet:
    the best fit first, then those with the most songs."""
    typed = words_of(query)
    ranked = []
    for one in choices:
        ranks = [_rank(t, words_of(one["name"])) for t in typed]
        if typed and None not in ranks:
            ranked.append((max(ranks), -one["count"], one))
    return [one for *_, one in sorted(ranked, key=lambda x: x[:2])]


def lyrics_lines(data: dict[str, Any]) -> list[LyricsLine]:
    """Stored lyrics, for `search`."""
    lines = [" ".join(w["text"] for w in ln["words"]) for ln in data["lines"]]
    plains = ["".join(f" {w}" for w in words_of(ln)) for ln in lines]
    after = [*plains[1:], ""][:len(plains)]  # none if there are no lines
    return [LyricsLine(*x) for x in zip(lines, plains, after, strict=True)]
