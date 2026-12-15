"""Finding songs by title, singer or lyrics (karaoke/search.py). The verses are by Hafez and
Burns."""

import pytest
from fastapi.testclient import TestClient

from karaoke.lyrics import from_plain_text
from karaoke.search import search, singers, sound
from karaoke.server import create_app

SONGS = [(title, artist) for title, artist in (
    ("Oghyanoos (Official Video) | سیاوش - اقیانوس", "Siavash"),
    ("Do Panjereh", "Googoosh"),
    ("Ghorbat", "Siavash Ghomayshi"),
    ("Pooste Shir", "Ebi"),
    ("شب عشق", "هٔایده"),
    ("Don't Stop", None),
    ("Café del Mar", "Energy 52"),
)]


def find(query: str) -> list[str]:
    songs = [{"id": title, "title": title, "artist": artist} for title, artist in SONGS]
    return [f.id.split(" (")[0] for f in search(query, songs, lambda _song: [])]


@pytest.mark.parametrize("query, titles", [
    ("gho", ["Ghorbat"]),
    ("SIAVASH", ["Oghyanoos", "Ghorbat"]),
    ("siavash ghorbat", ["Ghorbat"]),  # every word, in any order, title and singer
    ("ghorbat hayedeh", []),
    ("anoos", ["Oghyanoos"]),
    ("dont", ["Don't Stop"]), ("don’t", ["Don't Stop"]), ("cafe", ["Café del Mar"]),
    ("dopanjereh", []), ("do panj", ["Do Panjereh"]),
    ("", []), ("  ?! ", []),
])
def test_finds_the_title_and_the_singer(query, titles):
    assert find(query) == titles


@pytest.mark.parametrize("query, title", [
    ("غربت", "Ghorbat"), ("پنجره", "Do Panjereh"), ("گوگوش", "Do Panjereh"), ("ابی", "Pooste Shir"),
    ("hayedeh", "شب عشق"), ("eshgh", "شب عشق"),  # the other alphabet
    ("oqyanus", "Oghyanoos"), ("panjare", "Do Panjereh"), ("gogosh", "Do Panjereh"),
    ("qorbat", "Ghorbat"), ("gorbat", "Ghorbat"),  # another spelling
    ("اقيانوس", "Oghyanoos"),  # Arabic letters on the keyboard
])
def test_finds_persian_songs_however_they_are_written(query, title):
    assert find(query)[0] == title


def test_sounds_are_the_same_in_both_alphabets():
    for persian, latin in (("محمد", "mohammad"), ("خاطره", "khatereh"), ("شقایق", "shaghayegh"),
                           ("ژاله", "zhaleh"), ("چشم", "cheshm")):
        assert sound(persian) == sound(latin) != ""
    assert sound("panjare") == sound("panjereh") == sound("پنجره")


def test_the_best_ones_come_first():
    """Starts a word, then inside a word, then sounds alike."""
    songs = [{"id": t, "title": t, "artist": ""} for t in ("Mirshab", "Shabnam", "شب", "Banoo")]
    assert [f.id for f in search("shab", songs, lambda _s: [])] == ["Shabnam", "Mirshab", "شب"]


# ---------- with the library ------------------------------------------------------------

@pytest.fixture
def library(service):
    for sid, title, text in (
            ("hafez", "Ghazal 1", "که عشق آسان نمود اول\nولی افتاد مشکل‌ها"),
            ("burns", "A Red, Red Rose",
             "O my Luve is like a red rose\nThat's newly sprung in June"),
            ("june", "June", "nothing to see")):
        service.db.add_song(sid, title, "", f"/{sid}.mp3", None, False, 1.0, "ready")
        service.db.save_lyrics(sid, from_plain_text(text).to_dict(), "human", None, None, None)
    return service


def test_finds_the_line_that_is_sung(library):
    assert library.search("newly sprung") == [
        {"id": "burns", "line": "That's newly sprung in June"}]
    # over the end of a line; the line is the one where it begins
    assert library.search("نمود اول ولی") == [{"id": "hafez", "line": "که عشق آسان نمود اول"}]
    assert library.search("ولی افتاد")[0]["line"] == "ولی افتاد مشکل‌ها"
    assert library.search("ewly sprung") == []  # whole words, from their start
    assert library.search("june") == [{"id": "june", "line": None},
                                      {"id": "burns", "line": "That's newly sprung in June"}]


def test_lyrics_are_searched_only_from_enough_letters(library):
    assert library.search("red") == [{"id": "burns", "line": None}]
    assert library.search("luv") == []
    library.settings.update({"search_lyrics_from": 3})
    assert [f["id"] for f in library.search("luv")] == ["burns"]
    library.settings.update({"search_lyrics_from": 0})
    assert library.search("newly sprung") == []


def test_changed_lyrics_are_found_and_the_old_ones_not(library):
    assert library.search("newly")
    library.db.save_lyrics("burns", from_plain_text("My love is like a melody").to_dict(),
                           "human", None, None, None)
    assert library.search("newly") == []
    assert [f["id"] for f in library.search("melody")] == ["burns"]
    library.db.delete_song("burns")
    assert library.search("melody") == [] and "burns" not in library._searchable


def test_the_list_comes_with_what_was_found(library):
    client = TestClient(create_app(library, start_pipeline=False))
    everything = client.get("/api/songs").json()
    assert everything["found"] is None and len(everything["songs"]) == 3
    got = client.get("/api/songs", params={"q": "ghazal"}).json()
    assert got["found"] == [{"id": "hafez", "line": None}]
    assert len(got["songs"]) == 3  # the page still needs the others (progress, "ready" notes)
    assert client.get("/api/songs", params={"q": "zzz"}).json()["found"] == []


def test_singers_are_found_by_a_few_letters_in_either_alphabet():
    choices = [{"name": name, "count": n} for name, n in
               (("Arash & Ebi", 5), ("Ebi", 40), ("Googoosh", 83), ("Moein", 74))]
    found = lambda q: [x["name"] for x in singers(q, choices)]  # noqa: E731
    assert found("ebi") == ["Ebi", "Arash & Ebi"]  # the best fit first, then most songs
    assert found("گوگوش") == ["Googoosh"]
    assert found("ar eb") == ["Arash & Ebi"]
    assert found("") == found("zzz") == []
