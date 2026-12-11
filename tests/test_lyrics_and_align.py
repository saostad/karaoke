import numpy as np
import pytest

from karaoke.align import (
    Edges,
    Emissions,
    align,
    drop_unheard,
    follow_voice,
    heard_ratio,
    viterbi,
    word_tokens,
)
from karaoke.lyrics import (
    Line,
    Lyrics,
    Word,
    bare_word,
    from_lrc,
    from_plain_text,
    resplit_at_pauses,
    split_into_lines,
)


def test_plain_text_lines_and_words():
    lyr = from_plain_text("بیا بنویسیم\n\n  روی دیوار  \n")
    assert [ln.text for ln in lyr.lines] == ["بیا بنویسیم", "روی دیوار"]
    assert not lyr.timed


def test_lrc_spreads_words_inside_line():
    lyr = from_lrc("[ti:x]\n[00:10.00]یک دو\n[00:12.00]سه\n")
    assert lyr.timed
    first = lyr.lines[0].words
    assert (first[0].start, first[0].end, first[1].start, first[1].end) == (10.0, 11.0, 11.0, 12.0)
    assert lyr.lines[1].start == 12.0


def test_split_breaks_on_pause_and_length():
    words = [Word(str(i), i * 0.5, i * 0.5 + 0.4) for i in range(5)] + [Word("x", 10, 10.5)]
    lines = split_into_lines(words, max_words=3)
    assert [len(ln.words) for ln in lines] == [3, 2, 1]


def test_from_dict_rejects_bad_timing():
    with pytest.raises(ValueError, match="end is before start"):
        Lyrics.from_dict({"lines": [{"words": [{"text": "a", "start": 2, "end": 1}]}]})
    with pytest.raises(ValueError, match="'text' is required"):
        Lyrics.from_dict({"lines": [{"words": [{"text": " "}]}]})


def test_word_tokens_normalizes_arabic_variants():
    vocab = {"ی": 1, "ک": 2}
    # Arabic yeh/kaf and a diacritic map onto the Persian letters the model knows.
    assert word_tokens("كيَ", vocab) == [2, 1]


def _emissions(path: list[int], vocab_size: int, frame_sec=0.02) -> np.ndarray:
    """Log-probs where frame t strongly prefers token path[t]."""
    em = np.full((len(path), vocab_size), -10.0, dtype=np.float32)
    em[np.arange(len(path)), path] = -0.01
    return em


def test_word_tokens_finds_latin_letters_in_any_form():
    assert word_tokens("É’s", {"E": 1, "'": 2, "S": 3}) == [1, 2, 3]
    assert word_tokens("ÉS", {"é": 1, "e": 2, "s": 3}) == [1, 3]


def test_viterbi_finds_token_frames():
    blank = 0
    # frames: blank blank A A blank B blank
    em = _emissions([0, 0, 1, 1, 0, 2, 0], 3)
    spans = viterbi(em, [1, 2], blank)
    assert spans == [(2, 3), (5, 5)]


def test_viterbi_returns_none_when_text_cannot_fit():
    em = _emissions([0, 1], 3)
    assert viterbi(em, [1, 2, 1], 0) is None


def test_global_alignment_times_words():
    vocab = {"<pad>": 0, "|": 1, "ا": 2, "ب": 3}
    # 1 s of silence (50 frames), "ا" for 10 frames, gap, "ب" for 10 frames, silence
    path = [0] * 50 + [2] * 10 + [0, 1, 0] + [3] * 10 + [0] * 20
    em = Emissions(_emissions(path, 4), 0.02, vocab, blank_id=0, delim_id=1, model_id="test")
    out, stats = align(em, from_plain_text("ا ب"), min_score=-5)
    w1, w2 = out.lines[0].words
    assert w1.start == pytest.approx(1.0, abs=0.03)
    assert w2.start == pytest.approx(1.26, abs=0.03)
    assert w2.end == pytest.approx(1.46, abs=0.03)
    assert stats.mean_score > -1


def test_windowed_alignment_keeps_low_confidence_lines():
    vocab = {"<pad>": 0, "|": 1, "ا": 2, "ب": 3}
    path = [0] * 50 + [2] * 10 + [0] * 40
    em = Emissions(_emissions(path, 4), 0.02, vocab, blank_id=0, delim_id=1, model_id="test")
    rough = Lyrics.from_dict({"lines": [
        {"words": [{"text": "ا", "start": 0.9, "end": 1.3}]},
        {"words": [{"text": "ب", "start": 1.5, "end": 1.9}]},  # never sung → low score
    ]})
    out, stats = align(em, rough, min_score=-2)
    assert out.lines[0].words[0].start == pytest.approx(1.0, abs=0.03)
    assert stats.kept_lines == [1]
    assert out.lines[1].words[0].start == 1.5  # rough timing kept, not invented


def test_kept_line_does_not_overlap_previous_aligned_line():
    vocab = {"<pad>": 0, "|": 1, "ا": 2, "ب": 3}
    path = [0] * 50 + [2] * 30 + [0] * 40  # "ا" sung 1.0–1.6 s
    em = Emissions(_emissions(path, 4), 0.02, vocab, blank_id=0, delim_id=1, model_id="test")
    rough = Lyrics.from_dict({"lines": [
        {"words": [{"text": "ا", "start": 0.9, "end": 1.1}]},
        {"words": [{"text": "ب", "start": 1.2, "end": 1.9}]},  # not sung → kept, but clamped
    ]})
    out, stats = align(em, rough, min_score=-2)
    assert stats.kept_lines == [1]
    assert out.lines[1].start >= out.lines[0].end


def test_words_are_not_looked_for_in_the_next_line():
    vocab = {"<pad>": 0, "|": 1, "a": 2, "b": 3}
    # "a b" at 1.0 s and again at 2.0 s, where its "b" is clearer
    path = [0] * 50 + [2] * 10 + [0] * 5 + [3] * 10 + [0] * 25 + [2] * 10 + [0] * 5 + [3] * 10
    em = Emissions(_emissions([*path, *[0] * 50], 4), 0.02, vocab, 0, 1, "test")
    em.logprobs[65:75, 3] -= 1.0
    rough = Lyrics([_line("a b", 1.0, 1.5), _line("a b", 2.0, 2.5)])
    out, stats = align(em, rough, min_score=-5)
    starts = [w.start for ln in out.lines for w in ln.words]
    assert starts == pytest.approx([1.0, 1.3, 2.0, 2.3], abs=0.03)
    assert stats.aligned_lines == 2


def test_a_line_that_cannot_fit_leaves_the_others_alone():
    vocab = {"<pad>": 0, "|": 1, "a": 2, "b": 3}
    path = [0] * 50 + [2] * 10 + [0] * 60
    em = Emissions(_emissions(path, 4), 0.02, vocab, 0, 1, "test")
    rough = Lyrics([_line("a", 0.9, 1.3), _line("ab" * 300, 1.4, 2.0)])
    out, stats = align(em, rough, min_score=-5)
    assert out.lines[0].start == pytest.approx(1.0, abs=0.03)
    assert stats.kept_lines == [1] and out.lines[1].start == 1.4


def test_a_line_that_was_not_sung_ends_before_the_next_one():
    vocab = {"<pad>": 0, "|": 1, "a": 2, "b": 3}
    em = Emissions(_emissions([0] * 50 + [2] * 10 + [0] * 60, 4), 0.02, vocab, 0, 1, "test")
    rough = Lyrics([_line("b", 0.2, 1.4), _line("a", 1.5, 1.9)])
    out, stats = align(em, rough, min_score=-2)
    assert stats.kept_lines == [0]
    assert out.lines[1].start == pytest.approx(1.0, abs=0.03)
    assert (out.lines[0].start, out.lines[0].end) == (0.2, out.lines[1].start)


def _voice(sung: list[tuple[float, float]], seconds: float) -> np.ndarray:
    t = np.arange(int(seconds * 16000)) / 16000
    on = np.any([(a <= t) & (t < b) for a, b in sung], axis=0)
    return (np.sin(2 * np.pi * 220 * t) * np.where(on, 0.5, 0.001)).astype(np.float32)


def test_a_long_note_lasts_until_the_voice_stops():
    # "go on" is held for 4 s (with a short dip), a breath, then "once more"
    audio = _voice([(1.0, 3.0), (3.1, 5.4), (6.4, 9.0)], 12)
    lines = [Line([Word("go", 1.0, 1.3), Word("on", 1.3, 1.5)]),
             Line([Word("once", 6.6, 6.8), Word("more", 8.0, 8.2)])]
    follow_voice(lines, audio, 0.2)
    go, on, once, more = (w for ln in lines for w in ln.words)
    assert go.start == pytest.approx(1.0, abs=0.04) and go.end == on.start == 1.3
    assert on.end == pytest.approx(5.4, abs=0.04)
    assert once.start == pytest.approx(6.4, abs=0.04)  # when the voice comes in
    assert once.end == more.start == 8.0  # held until the next word
    assert more.end == pytest.approx(9.0, abs=0.04)


def test_the_voice_is_not_followed_when_that_is_off_or_there_is_none():
    for audio, level in ((_voice([(0, 4)], 4), 0.0), (np.zeros(64000, np.float32), 0.2),
                         (np.zeros(0, np.float32), 0.2)):
        line = Line([Word("on", 1.0, 1.2)])
        follow_voice([line], audio, level)
        assert (line.start, line.end) == (1.0, 1.2)


def test_resplit_breaks_at_longest_pause():
    t = [0, 0.5, 1.0, 1.5, 3.5, 4.0, 4.5]  # long pause before the 5th word
    words = [Word(str(i), s, s + 0.4) for i, s in enumerate(t)]
    lines = resplit_at_pauses([Line(words)], max_words=5)
    assert [len(ln.words) for ln in lines] == [4, 3]
    short = [Line(words[:3])]
    assert resplit_at_pauses(short, max_words=5) == short


def _heard_setup():
    """2 s of vocals where the CTC model hears 'ابپ' at 0–1 s and only music after."""
    vocab = {"<pad>": 0, "|": 1, "ا": 2, "ب": 3, "پ": 4, "ت": 5}
    path = [0, 2, 2, 0, 3, 3, 0, 4, 4, 0] * 5 + [0] * 50
    return Emissions(_emissions(path, 6), 0.02, vocab, blank_id=0, delim_id=1, model_id="t")


def _line(text, start, end):
    return Line([Word(w, start, end) for w in text.split()])


def test_heard_ratio_is_high_for_sung_text_and_low_for_made_up_text():
    em = _heard_setup()
    assert heard_ratio(em, _line("اب پ", 0.0, 0.2)) == pytest.approx(1.0)
    assert heard_ratio(em, _line("تتتت تتت", 1.0, 2.0)) == 0.0  # nothing sung there


def test_drop_unheard_removes_only_lines_below_the_threshold():
    em = _heard_setup()
    lyrics = Lyrics([_line("اب پ", 0.0, 0.2), _line("تتتت تتت", 1.0, 2.0)])
    kept, dropped = drop_unheard(em, lyrics, min_heard=0.25)
    assert [ln.text for ln in kept.lines] == ["اب پ"]
    assert dropped == [(1.0, "تتتت تتت", 0.0)]


# ---------- models that know pieces of words, and where words start and end (Cohere) ----

def test_viterbi_hears_equal_words_apart():
    """"ooh ooh": two equal tokens need a blank between them, or they are one long one."""
    em = _emissions([1, 1, 1, 1, 0, 0], 2)
    em[5] = [-0.05, -3.0]  # a faint second one, not half of the long first one
    assert viterbi(em, [1, 1], 0) == [(0, 3), (5, 5)]
    assert viterbi(em[:2], [1, 1], 0) is None


PIECES = {"<blank>": 0, "wait": 1, "ing": 2}


def _pieces(path, edges=None) -> Emissions:
    return Emissions(_emissions(path, 3), 0.08, PIECES, blank_id=0, delim_id=None, model_id="c",
                     encode=lambda w: {"waiting": [1, 2], "wait": [1]}.get(w, []), edges=edges)


def test_fast_words_get_half_frames():
    out, stats = align(_pieces([1, 2, 1]), Lyrics([_line("waiting waiting", 0.0, 0.24)]), -20, 0)
    a, b = out.lines[0].words
    assert stats.kept_lines == [] and 0 <= a.start < b.start < 0.24


def _edges(starts: list[float], ends: list[float], seconds: float) -> Edges:
    scores = np.full((int(seconds * 100) + 1, 2), -8.0)
    for column, times in enumerate((starts, ends)):
        for t in times:
            scores[round(t * 100), column] = -0.1
    return Edges(scores, 0.01, window=20, penalty=0.05, shortest=6)


def test_words_start_and_end_where_the_model_hears_it():
    path = [0] * 10 + [1] * 3 + [0] * 10 + [1] * 3 + [0] * 10  # words at 0.8 s and 1.84 s
    # 0.97 s is as likely as 0.87 s, but further from the word; 0.55 s is too far
    edges = _edges([0.55, 0.87, 0.97, 1.78], [1.11, 2.02], len(path) * 0.08)
    out, _ = align(_pieces(path, edges), Lyrics([_line("wait wait", 0.5, 2.5)]), -20)
    assert [(w.start, w.end) for w in out.lines[0].words] == [(0.87, 1.11), (1.78, 2.02)]


def test_words_keep_their_order_when_their_edges_are_close():
    path = [0, 1, 0, 1, 0, 0]
    edges = _edges([0.10, 0.24], [0.11, 0.26], len(path) * 0.08)
    out, _ = align(_pieces(path, edges), Lyrics([_line("wait wait", 0.0, 0.48)]), -20, 0)
    a, b = out.lines[0].words
    assert a.start + 0.06 <= a.end <= b.start and b.start + 0.06 <= b.end


def test_scores_of_a_model_that_only_places_words_are_not_used():
    path = [0] * 5 + [1] * 2 + [0] * 5
    em = _pieces(path, _edges([0.4], [0.6], len(path) * 0.08))
    em.logprobs -= 40  # what Cohere's timing layer gives for words that are right
    out, stats = align(em, Lyrics([_line("wait", 0.0, 0.96)]), min_score=-4)
    assert not em.scores_tell and stats.kept_lines == [] and out.lines[0].start == 0.4


def test_bare_words_keep_the_apostrophes_that_belong_to_them():
    words = "'Cause lovin', 'hello' “Hey,” doin’) I’m (ooh) ... «سلام»".split()
    assert [bare_word(w) for w in words] == \
        ["'Cause", "lovin'", "hello", "Hey", "doin'", "I'm", "ooh", "", "سلام"]
    assert [bare_word(w) for w in "¿Qué ¡pa' acá!".split()] == ["Qué", "pa'", "acá"]
