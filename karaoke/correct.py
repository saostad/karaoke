"""Fix misheard words: match a transcription to the song's real lyrics and take their words.

The speech model writes down what it hears, so it often swaps a word for one that sounds
alike (غصه → خصه). The real lyrics have the right words but not what was sung exactly: they
may leave out a repeated chorus, or have a verse this recording skips. So the transcription
says what was sung and when, and the lyrics only say how it is written:

1. `match` finds the cheapest way to read the transcription, letter by letter, as pieces of
   the lyrics. A piece can start at any line (a repeated chorus, a skipped verse), and words
   that are nowhere in the lyrics can be left out of it. Letters Persian pronounces the same
   (ز ذ ض ظ) hardly count as a difference.
2. `Match.score` is how much of the transcription the lyrics explain. The lyrics of another
   song score low, so a wrong search result is never used.
3. `fix` writes the matched words the way the lyrics do, and keeps everything else as heard.

Nothing here needs the AI libraries, the network or the database.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import numpy as np

from .lyrics import Line, Lyrics, Word, bare_word, normalize_for_alignment

_LETTERS = re.compile(r"[^\w]|_")
_LATIN = re.compile(r"[A-Za-zÀ-ɏ]")

# Letters that sound the same in Persian, and ones close enough to be misheard when sung.
SAME_SOUND = ("زذضظ", "سثص", "تط", "قغ", "هح", "اعء")
CLOSE_SOUND = ("بپ", "دتط", "کگقغخ", "جچشژ", "زذضظسثص", "وفب", "منل", "رل", "یا", "وا", "هحخ", "یه")


TIE = 0.01  # far below any real difference


@dataclass(frozen=True)
class MatchOptions:
    jump_cost: float = 4.0  # starting at another line of the lyrics, in letters
    word_jump_cost: float = 6.0  # starting in the middle of a line
    unmatched_cost: float = 0.6  # per letter that is nowhere in the lyrics
    same_sound_cost: float = 0.1
    close_sound_cost: float = 0.6
    min_line_score: float = 0.4  # a lyrics line matching less than this stays as heard
    max_added_words: int = 2  # words in a row the model missed inside a line it heard
    max_extra_letters: int = 3  # a word this short it heard inside a line but isn't in it
    arabic: bool = False  # the lyrics are Arabic: its letters stay as written (ي, not Persian ی)


@dataclass
class Text:
    """Words flattened to comparable letters; `owner[k]` is the word letter k belongs to."""

    words: list[str]
    line_of: list[int]
    letters: str = ""
    owner: list[int] = field(default_factory=list)

    def __post_init__(self) -> None:
        parts = []
        for i, word in enumerate(self.words):
            text = letters_of(word)
            parts.append(text)
            self.owner.extend([i] * len(text))
        self.letters = "".join(parts)


def letters_of(word: str) -> str:
    return _LETTERS.sub("", normalize_for_alignment(word).replace("آ", "ا")).lower()


def _flatten(lyrics: Lyrics) -> Text:
    pairs = [(w.text, i) for i, ln in enumerate(lyrics.lines) for w in ln.words]
    return Text([t for t, _ in pairs], [i for _, i in pairs])


def _cost_table(a: str, b: str, opts: MatchOptions) -> np.ndarray:
    """Cost of reading each letter of `a` as each letter of `b`."""
    ua, ia = np.unique(list(a), return_inverse=True)
    ub, ib = np.unique(list(b), return_inverse=True)
    table = np.ones((len(ua), len(ub)), dtype=np.float32)
    for x, p in enumerate(ua):
        for y, q in enumerate(ub):
            if p == q:
                table[x, y] = 0.0
            elif any(p in g and q in g for g in SAME_SOUND):
                table[x, y] = opts.same_sound_cost
            elif any(p in g and q in g for g in CLOSE_SOUND):
                table[x, y] = opts.close_sound_cost
    return table[ia][:, ib]


@dataclass
class Block:
    """Heard words [h0, h1) read as lyrics words [r0, r1); either side can be empty."""

    h0: int
    h1: int
    r0: int
    r1: int  # r0 = r1 = -1: not in the lyrics
    cost: float = 0.0
    letters: int = 0  # heard letters
    lyrics_letters: int = 0


@dataclass
class Match:
    heard: Text
    lyrics: Text
    blocks: list[Block]  # in the order sung, covering every heard word
    score: float  # 0..1, share of the heard letters the lyrics explain


def match(heard: Lyrics, lyrics: Lyrics, opts: MatchOptions | None = None) -> Match:
    """Read the heard words as pieces of the lyrics, at the lowest total cost."""
    opts = opts or MatchOptions()
    h, r = _flatten(heard), _flatten(lyrics)
    n, m = len(h.letters), len(r.letters)
    if not n or not m:
        return Match(h, r, [Block(0, len(h.words), -1, -1)], 0.0)
    sub = _cost_table(h.letters, r.letters, opts)
    h_edge, r_edge = _word_edges(h.owner), _word_edges(r.owner)
    # Of equally good readings, take the one where words start together.
    sub = sub + TIE * (h_edge[:-1, None] != r_edge[None, :-1])
    line_edge = np.array([k == 0 or (k < m and r.line_of[r.owner[k]] !=
                                     r.line_of[r.owner[k - 1]]) for k in range(m + 1)])
    enter = np.where(line_edge, opts.jump_cost,
                     np.where(r_edge, opts.word_jump_cost, np.inf))
    enter[m] = np.inf  # nothing left to read there
    column = np.arange(m + 1)

    # cost[j]: cheapest reading of the first i letters that has just read letter j of the
    # lyrics. outside: the same, but not in the lyrics at the moment. Going from one place in
    # the lyrics to another leaves them (free) and enters again (enter[j]).
    cost = enter.copy()
    outside = 0.0
    extra = np.zeros((n + 1, m + 1), dtype=bool)  # heard letter i has no letter in the lyrics
    skipped = np.zeros((n + 1, m + 1), dtype=np.int32)  # lyrics letters skipped[j]..j not heard
    entered = np.zeros((n + 1, m + 1), dtype=bool)
    entered[0] = np.isfinite(enter)
    left_at = np.full(n + 1, -1, dtype=np.int32)
    for i in range(1, n + 1):
        read = np.full(m + 1, np.inf)
        read[1:] = cost[:-1] + sub[i - 1]
        extra[i] = cost + 1.0 < read
        row = np.minimum(read, cost + 1.0) - column
        low = np.minimum.accumulate(row)
        skipped[i] = np.maximum.accumulate(np.where(row <= low, column, 0))
        cost = low + column
        outside += opts.unmatched_cost
        if h_edge[i]:
            leave = np.where(r_edge, cost, np.inf)
            j = int(np.argmin(leave))
            if leave[j] < outside:
                outside, left_at[i] = float(leave[j]), j
            entered[i] = outside + enter < cost
            cost = np.where(entered[i], outside + enter, cost)
    steps = _walk_back(n, extra, skipped, entered, left_at)
    blocks = _blocks(h, r, sub, steps, h_edge, r_edge)
    explained = sum(max(0.0, b.letters - b.cost) for b in blocks if b.r0 >= 0)
    return Match(h, r, blocks, explained / n)


def _word_edges(owner: list[int]) -> np.ndarray:
    return np.array([k in (0, len(owner)) or owner[k] != owner[k - 1]
                     for k in range(len(owner) + 1)])


def _walk_back(n: int, extra, skipped, entered, left_at) -> list[tuple[str, int, int]]:
    """The steps of the cheapest reading, in order: ("read", i, j), ("extra", i, -1),
    ("skip", -1, j), ("outside", i, -1), and ("cut", -1, -1) where it leaves or enters."""
    steps: list[tuple[str, int, int]] = []
    i, j = n, -1  # j = -1: outside the lyrics
    while True:
        if j < 0:
            if left_at[i] >= 0:
                steps.append(("cut", -1, -1))
                j = int(left_at[i])
            elif i == 0:
                break
            else:
                i -= 1
                steps.append(("outside", i, -1))
                continue
        elif entered[i][j]:
            steps.append(("cut", -1, -1))
            j = -1
            # It entered here from outside, where it may have arrived from elsewhere.
            continue
        start = int(skipped[i][j])
        steps.extend(("skip", -1, k) for k in range(j - 1, start - 1, -1))
        j = start
        i -= 1
        if extra[i + 1][j]:
            steps.append(("extra", i, -1))
        else:
            j -= 1
            steps.append(("read", i, j))
    return steps[::-1]


def _blocks(h: Text, r: Text, sub, steps, h_edge, r_edge) -> list[Block]:
    """Cut the reading wherever a word ends on both sides at once."""
    h_word, r_word = h.owner + [len(h.words)], r.owner + [len(r.words)]
    blocks: list[Block] = []
    i = j = 0  # letters read so far on each side
    cur: list[tuple[str, int, int]] = []

    def close() -> None:
        hs = [a for _, a, _ in cur if a >= 0]
        rs = [b for _, _, b in cur if b >= 0]
        if cur:
            h0 = h_word[hs[0]] if hs else h_word[i]
            inside = cur[0][0] != "outside"
            r0 = h_r = -1
            if inside:
                r0 = r_word[rs[0]] if rs else r_word[j]
                h_r = r_word[rs[-1]] + 1 if rs else r0
            cost = sum(float(sub[a, b]) if kind == "read" else float(inside)
                       for kind, a, b in cur)
            blocks.append(Block(h0, h_word[hs[-1]] + 1 if hs else h0, r0, h_r, cost,
                                len(hs), len(rs)))
            cur.clear()

    for step in steps:
        kind, a, b = step
        if kind == "cut":
            close()
            continue
        cur.append(step)
        i = a + 1 if a >= 0 else i
        j = b + 1 if b >= 0 else j
        if h_edge[i] and (kind == "outside" or r_edge[j]):
            close()
    close()
    for b, nxt in zip(blocks, blocks[1:], strict=False):  # words without letters ("...")
        b.h1 = nxt.h0
    blocks[0].h0, blocks[-1].h1 = 0, len(h.words)
    return blocks


# Writing the result ---------------------------------------------------------------------


@dataclass
class Change:
    at: float | None  # seconds
    heard: str
    fixed: str


@dataclass
class Fixed:
    lyrics: Lyrics
    changes: list[Change]
    unmatched_words: int  # heard words that are not in the lyrics, kept as heard


_CLEAN = str.maketrans({"ي": "ی", "ى": "ی", "ك": "ک"})
_EDGES = re.compile(r"^[^\w]+|[^\w]+$")
_EDGES_LATIN = re.compile(r"^[^\w']+|[^\w']+$")
_STOPS = re.compile(r"[؛;،,.:]+$")  # the speech model ends phrases with these
_ZWNJ = "\u200c"
_ONE_LETTER_WORDS = "وی"  # the only ones Persian has; others in lyrics are slips ("أ" for از)


def clean_word(text: str, arabic: bool = False) -> str:
    """A lyrics word for the screen: Persian letters (Arabic ones in Arabic lyrics), no
    brackets, commas or dots around it."""
    bare = _EDGES.sub("", text if arabic else text.translate(_CLEAN))
    return _EDGES_LATIN.sub("", bare_word(text)) if _LATIN.match(bare) else bare


def _calm(words: list[str]) -> list[str]:
    """LYRICS WRITTEN LIKE THIS, in small letters."""
    text = "".join(words)
    if sum(c.isupper() for c in text) <= sum(c.islower() for c in text):
        return words
    return [re.sub(r"^i\b", "I", w.lower()) for w in words]


def _keep_spelling(heard: list[str], lyrics: list[str]) -> bool:
    """Whether the lyrics only spell the heard words differently, so they stay as heard.
    Not in English: there the lyrics know best ("its" and "it's")."""
    if any(_LATIN.search(w) for w in lyrics):
        return False
    a, b = ("".join(map(letters_of, ws)) for ws in (heard, lyrics))
    if heard and len(b) == 1 and not b.isascii() and b not in _ONE_LETTER_WORDS:
        return True
    if a != b:
        # The و in خوا is silent, and lyrics typed by ear often leave it out (میخای).
        return "خوا" in a and a.replace("خوا", "خا") == b

    def cuts(words: list[str]) -> set[int]:
        out, k = set(), 0
        for part in (p for w in words for p in w.split(_ZWNJ)):
            k += len(letters_of(part))
            out.add(k)
        return out

    def long_a(words: list[str]) -> set[int]:
        text = "".join(_LETTERS.sub("", w) for w in words)
        return {k for k, ch in enumerate(text) if ch == "آ"}

    # می‌شم, میشم and می شم are the same; "غمب تازم" and "غم بتازم", "از آدم" and "آزادم" not.
    x, y = cuts(heard), cuts(lyrics)
    return (x <= y or y <= x) and long_a(lyrics) <= long_a(heard)


OUTSIDE, INSIDE = -2, -1  # not in the lyrics; in them, inside a group of words kept as heard


@dataclass
class _Out:
    word: Word
    passage: int
    lyrics_word: int = OUTSIDE  # position in the lyrics (of the last one, if it is several)
    first_word: int = OUTSIDE
    lyrics_line: int = OUTSIDE


def fix(heard: Lyrics, found: Match, opts: MatchOptions | None = None) -> Fixed:
    """The heard lyrics with the matched words written as in the song's lyrics.

    Lines stay the passages they were (the aligner times a passage as a whole); words that end
    a line of the lyrics are marked `line_end` so the passage can be split there afterwards.
    """
    opts = opts or MatchOptions()
    h, r = found.heard, found.lyrics
    words = [w for ln in heard.lines for w in ln.words]
    written_as = _calm([clean_word(w, opts.arabic) for w in r.words])
    out: list[_Out] = []
    changes: list[Change] = []
    unmatched = 0
    for part in _by_line(found):
        sung, written = sum(b.letters for b in part), sum(b.lyrics_letters for b in part)
        cost = sum(b.cost for b in part)
        known = part[0].r0 >= 0 and 1 - cost / max(sung, written, 1) >= opts.min_line_score
        for n, b in enumerate(part):
            old = words[b.h0:b.h1]
            if known and old and b.r0 == b.r1 and 0 < n < len(part) - 1 and \
                    b.letters <= opts.max_extra_letters:
                changes.append(Change(old[0].start, " ".join(w.text for w in old), ""))
                continue
            new = [(k, t) for k in range(b.r0, b.r1) if (t := written_as[k])] if known else []
            if not new or (old and _keep_spelling([w.text for w in old], [t for _, t in new])):
                inside = bool(known and new)
                for k, w in enumerate(old, b.h0):
                    text = _STOPS.sub("", w.text) or w.text if inside else w.text
                    out.append(_Out(Word(text, w.start, w.end, w.line_end), h.line_of[k]))
                    if inside:
                        out[-1].lyrics_word = b.r1 - 1 if k == b.h1 - 1 else INSIDE
                        out[-1].first_word = b.r0 if k == b.h0 else INSIDE
                        out[-1].lyrics_line = r.line_of[b.r1 - 1]
                unmatched += 0 if known else len(old)
            elif old or len(new) <= opts.max_added_words:
                where = h.line_of[b.h0 if old else max(b.h0 - 1, 0)]
                made = _spread([t for _, t in new], old, out[-1].word if out else None)
                out.extend(_Out(w, where, k, k, r.line_of[k])
                           for w, (k, _) in zip(made, new, strict=True))
                was, now = " ".join(w.text for w in old), " ".join(t for _, t in new)
                if was.lower() != now.lower():
                    changes.append(Change(made[0].start, was, now))
    for o, nxt in zip(out, [*out[1:], None], strict=True):
        k = o.lyrics_word
        ends = k >= 0 and (k + 1 == len(r.words) or r.line_of[k + 1] != r.line_of[k])
        # ... or the singer goes on with another line before the end of this one.
        left = nxt is not None and OUTSIDE not in (o.lyrics_line, nxt.lyrics_line) and \
            o.lyrics_line != nxt.lyrics_line
        own = o.lyrics_line == OUTSIDE and o.word.line_end  # where the model heard an end
        o.word.line_end = ends or left or own
    _rejoin(out)
    passages: dict[int, list[Word]] = {}
    for o in out:
        passages.setdefault(o.passage, []).append(o.word)
    return Fixed(Lyrics([Line(passages[k]) for k in sorted(passages)]), changes, unmatched)


def _rejoin(out: list[_Out], most: int = 2, reach: float = 1.5) -> None:
    """Keep a line of the lyrics together when a pause cuts off only a word or two of it:
    "... برگردی با" | "خودم میگم" and "به لبای خسته‌ی" | "ما نمی‌تونیم". Those words join the
    rest of their line, if that is within reach of the aligner (seconds)."""
    i = 1
    while i < len(out):
        a, b = out[i - 1], out[i]
        if b.passage != a.passage and a.lyrics_word >= 0 and not a.word.line_end and \
                b.first_word == a.lyrics_word + 1:
            before = _rest_of_line(out, i - 1, -1)
            after = _rest_of_line(out, i, +1)
            near = a.word.end is None or b.word.start is None or \
                b.word.start - a.word.end <= reach
            if before <= most and before <= after and i > before and \
                    out[i - 1 - before].passage == a.passage:
                for o in out[i - before:i]:
                    o.passage = b.passage
                    o.word.start = o.word.end = b.word.start
            elif after <= most and near and i + after < len(out) and \
                    out[i + after].passage == b.passage:
                for o in out[i:i + after]:
                    o.passage = a.passage
        i += 1


def _rest_of_line(out: list[_Out], i: int, step: int) -> int:
    """How many words from word i on (or back) are of the same line of the lyrics."""
    n, line = 0, out[i].lyrics_line
    while 0 <= i < len(out) and out[i].lyrics_line == line and \
            not (step < 0 and n and out[i].word.line_end):
        n += 1
        if step > 0 and out[i].word.line_end:
            break
        i += step
    return n


def _by_line(found: Match) -> list[list[Block]]:
    """Blocks grouped by the line of the lyrics they read; blocks outside on their own."""
    parts: list[list[Block]] = []
    line_of = found.lyrics.line_of
    for b in found.blocks:
        prev = parts[-1][-1] if parts else None
        if prev is not None and prev.r0 >= 0 and b.r0 == prev.r1 and (
                b.r0 == b.r1 or line_of[b.r0] == line_of[parts[-1][0].r0]):
            parts[-1].append(b)
        else:
            parts.append([b])
    return parts


def _spread(new: list[str], old: list[Word], prev: Word | None) -> list[Word]:
    """New words over the time of the ones they replace, by length (the aligner refines it)."""
    start = old[0].start if old else (prev.end if prev else None)
    end = old[-1].end if old else start
    if start is None or end is None:
        return [Word(t) for t in new]
    sizes = [max(len(letters_of(t)), 1) for t in new]
    at = [round(float(start + (end - start) * x / sum(sizes)), 3)
          for x in np.cumsum([0, *sizes])]
    return [Word(t, a, b) for t, a, b in zip(new, at, at[1:], strict=False)]
