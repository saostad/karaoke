"""Fixing misheard words with the song's real lyrics (karaoke/correct.py). The verses are by
Hafez and Saadi."""

import pytest

from karaoke.correct import MatchOptions, fix, match
from karaoke.lyrics import Line, Lyrics, Word, from_plain_text, split_for_display

HAFEZ = """که عشق آسان نمود اول ولی افتاد مشکل‌ها
به بوی نافه‌ای کاخر صبا زان طره بگشاید
ز تاب جعد مشکینش چه خون افتاد در دل‌ها
مرا در منزل جانان چه امن عیش چون هر دم
جرس فریاد می‌دارد که بربندید محمل‌ها"""
SAADI = """بنی آدم اعضای یکدیگرند
که در آفرینش ز یک گوهرند
چو عضوی به درد آورد روزگار
دگر عضوها را نماند قرار"""


def heard(*passages: str, seconds=10.0) -> Lyrics:
    """Passages as the transcriber makes them: words spread evenly, a pause between."""
    lines = []
    for i, text in enumerate(passages):
        words, t0 = text.split(), i * (seconds + 2)
        step = seconds / len(words)
        lines.append(Line([Word(w, t0 + k * step, t0 + (k + 1) * step)
                           for k, w in enumerate(words)]))
    return Lyrics(lines)


def run(h: Lyrics, lyrics: str, **opts):
    o = MatchOptions(**opts)
    return fix(h, match(h, from_plain_text(lyrics), o), o)


def shown(fixed) -> list[str]:
    return [ln.text for ln in split_for_display(fixed.lyrics.lines, 20, 0.08)]


def test_misheard_words_are_written_as_in_the_lyrics_and_keep_their_time():
    h = heard("که عشق آسون نمود اول ولی افتاد مشکلات", "ز طاب جهد مشکینش چه خون افتاد در دلها")
    out = run(h, HAFEZ)
    assert shown(out) == ["که عشق آسان نمود اول ولی افتاد مشکل‌ها",
                          "ز تاب جعد مشکینش چه خون افتاد در دلها"]
    assert [(c.heard, c.fixed) for c in out.changes] == [
        ("آسون", "آسان"), ("مشکلات", "مشکل‌ها"), ("طاب", "تاب"), ("جهد", "جعد")]
    old = [w for ln in h.lines for w in ln.words]
    new = [w for ln in out.lyrics.lines for w in ln.words]
    assert [w.start for w in new] == pytest.approx([w.start for w in old], abs=0.001)
    assert [w.end for w in new] == pytest.approx([w.end for w in old], abs=0.001)


def test_another_songs_lyrics_match_almost_nothing():
    h = heard(*HAFEZ.splitlines())
    assert match(h, from_plain_text(HAFEZ)).score > 0.95
    assert match(h, from_plain_text(SAADI)).score < 0.1
    assert match(h, from_plain_text("...")).score == 0.0


def test_a_repeated_chorus_missing_from_the_lyrics_is_fixed_every_time():
    chorus, verse = SAADI.splitlines()[0], SAADI.splitlines()[2]
    h = heard("بنی آدم اعزای یکدیگرند", verse, "بنی آدم اعضای یک دیگرن", "بنی عادم اعضای یکدیگرند")
    assert shown(run(h, SAADI)) == [chorus, verse, chorus, chorus]


def test_words_that_are_not_in_the_lyrics_stay_as_heard():
    h = heard("بنی آدم اعضای یکدیگرند", "سلام به همه دوستان خوب تهران",
              "چو عضوی به درد آورد روزگار")
    out = run(h, SAADI)
    assert shown(out)[1] == "سلام به همه دوستان خوب تهران"
    assert out.unmatched_words == 6 and out.changes == []


def test_spelling_that_is_only_different_stays_as_heard():
    lyrics = "دلم میخاد که هر شب خواب تو رو ببینم\nمی شینم زیر بارون تا صبح میشم بیدار"
    h = heard("دلم میخواد که هر شب خواب تو رو ببینم؛", "می‌شینم زیر بارون تا صبح می‌شم بیدار")
    out = run(h, lyrics)
    assert out.changes == []
    assert shown(out) == ["دلم میخواد که هر شب خواب تو رو ببینم",
                          "می‌شینم زیر بارون تا صبح می‌شم بیدار"]


@pytest.mark.parametrize(("said", "real"), [("غمب تازم", "غم بتازم"), ("از آدم", "آزادم")])
def test_same_letters_cut_into_other_words_are_fixed(said, real):
    rest = "که در آفرینش ز یک گوهرند"
    out = run(heard(f"{rest} {said}"), f"{rest} {real}")
    assert out.lyrics.lines[0].text == f"{rest} {real}"


def test_missed_words_are_added_but_long_gaps_are_not():
    full = HAFEZ.splitlines()[0]
    assert shown(run(heard("که عشق آسان اول ولی افتاد مشکل‌ها"), HAFEZ)) == [full]
    out = run(heard("که عشق آسان اول ولی افتاد مشکل‌ها"), HAFEZ, max_added_words=0)
    assert shown(out) == ["که عشق آسان اول ولی افتاد مشکل‌ها"]


def test_a_short_made_up_word_inside_a_line_is_removed():
    h = heard("چو عضوی به به درد آورد روزگار")
    out = run(h, SAADI)
    assert shown(out) == ["چو عضوی به درد آورد روزگار"]
    assert [(c.heard, c.fixed) for c in out.changes] == [("به", "")]
    assert shown(run(h, SAADI, max_extra_letters=0)) == ["چو عضوی به به درد آورد روزگار"]


def test_passages_are_split_into_the_songs_own_lines():
    one_passage = " ".join(SAADI.splitlines()[:3])
    assert shown(run(heard(one_passage), SAADI)) == SAADI.splitlines()[:3]


@pytest.mark.parametrize(("first", "second"), [
    ("بنی آدم اعضای یکدیگرند که", "در آفرینش ز یک گوهرند"),  # first word before the pause
    ("که در آفرینش ز یک", "گوهرند چو عضوی به درد آورد روزگار"),  # last word after it
])
def test_a_line_cut_by_a_pause_stays_together(first, second):
    h = heard(first, second)
    for w in h.lines[1].words:  # a breath, not a long pause
        w.start, w.end = w.start - 1.5, w.end - 1.5
    out = run(h, SAADI)
    assert "که در آفرینش ز یک گوهرند" in shown(out)
    times = [w.start for ln in out.lyrics.lines for w in ln.words]
    assert times == sorted(times)


def test_brackets_and_arabic_letters_in_the_lyrics_are_cleaned():
    out = run(heard("چو عزوی به درد آورد روزگار"), "(چو عضوي به درد آورد روزگار)، [x2]")
    assert shown(out) == ["چو عضوی به درد آورد روزگار"]


def test_arabic_lyrics_keep_their_own_letters():
    out = run(heard("يا حبيبي انت عمري"), "(يا حبيبي انت عمري)، [x2]", arabic=True)
    assert shown(out) == ["يا حبيبي انت عمري"]  # ي, not Persian's ی


# ---------- English ---------------------------------------------------------------------

ROSES = """O my Luve is like a red, red rose
That's newly sprung in June;
'Til a' the seas gang dry, my dear,
I'm singin' still (my dear)"""


def test_english_words_are_written_as_in_the_lyrics():
    """Apostrophes and capitals too; only other words count as a change."""
    out = run(heard("Oh my love is like a red red rose thats newly strung in june",
                    "Till all the seas gang dry My dear I'm singing still my dear"), ROSES)
    assert shown(out) == ["O my Luve is like a red red rose", "That's newly sprung in June",
                          "'Til a' the seas gang dry my dear", "I'm singin' still my dear"]
    changed = [(c.heard, c.fixed) for c in out.changes]
    assert ("strung", "sprung") in changed and ("singing", "singin'") in changed
    assert ("thats", "That's") in changed
    assert not any("june" in old for old, _ in changed)


def test_lyrics_in_capitals_are_not_shouted():
    out = run(heard("that's newly strung in june", "i'm singing still my dear"), ROSES.upper())
    assert shown(out) == ["that's newly sprung in june", "I'm singin' still my dear"]
