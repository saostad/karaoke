"""Choosing which songs to list: by the language they are sung in and by their singer."""

from fastapi.testclient import TestClient

from karaoke import server
from karaoke.lyrics import from_plain_text
from karaoke.service import singer_key, singer_name


def add(service, sid, artist, language=None, status="ready", lyrics=None):
    service.db.add_song(sid, sid, artist, f"/{sid}.mp3", None, False, 60.0, status)
    if language:
        service.db.update_song(sid, language=language, language_source="ai")
    if lyrics:
        service.db.save_lyrics(sid, from_plain_text(lyrics).to_dict(), "human", None, None, None)


def test_spellings_of_a_singer_are_one():
    assert singer_key("Googoosh") == singer_key(" googoosh") == singer_key("GOOGOOSH")
    assert singer_key("Céline Dion") == singer_key("Celine  Dion")
    assert singer_key("Siavash") != singer_key("Siavash Ghomayshi")
    assert singer_key(None) == singer_key("") == ""


def test_the_download_site_in_a_singers_name_is_not_part_of_it():
    for tagged in ("Arash [www.IranMusic.Me]", "Arash ~ UpMusic", "Arash(www.Ahangeto.com)",
                   "Arash | www.irhits.org |", "Arash WwW.Pop-Music.Ir", "Arash - Msbmusic.IR",
                   "Arash @GolsarMusic", "\ufeffArash [ GuitarMusics.com ]"):
        assert singer_name(tagged) == "Arash", tagged
        assert singer_key(tagged) == singer_key("Arash")
    assert singer_name("Farzamarz Assef-sOngBsOng4.cOm & sOngBsOng.cOm") == "Farzamarz Assef"
    # Names with dots and brackets of their own, and a site with no singer, stay as they are.
    for name in ("will.i.am", "Mr. Probz", "Arash & Ebi", "Chesme Palan (Shahram)",
                 "Www.Ganja2Music.BIZ", "@bandari_music"):
        assert singer_name(name) == name


def test_the_singers_name_in_the_filter_is_without_the_site(service):
    add(service, "a", "Arash [www.IranMusic.Me]", "fa")
    add(service, "b", "Arash ~ UpMusic", "fa")
    add(service, "c", "Arash", "fa")
    _, choices = service.filter_songs(service.list_songs())
    assert choices["singers"] == [{"key": singer_key("Arash"), "name": "Arash", "count": 3}]


def test_songs_by_language_and_singer(service):
    add(service, "pol", "Googoosh", "fa")
    add(service, "panjereh", "googoosh", "fa")
    add(service, "old", "Dariush", lyrics="بوی گندم")  # from before languages: by its letters
    add(service, "heart", "Céline Dion", "en")
    add(service, "infiel", "Marília Mendonça", "pt")
    add(service, "new", "Googoosh", status="processing")  # language not known yet
    with TestClient(server.create_app(service, start_pipeline=False)) as c:
        def listed(**params):
            res = c.get("/api/songs", params=params).json()
            return sorted(s["id"] for s in res["songs"]), res["filters"]

        songs = {s["id"]: s for s in c.get("/api/songs").json()["songs"]}
        assert songs["old"]["language"] == "fa"
        assert songs["old"]["singer"] == "dariush"
        ids, filters = listed()
        assert len(ids) == 6
        assert filters["languages"] == [{"code": "fa", "name": "Persian", "count": 3},
                                        {"code": "en", "name": "English", "count": 1},
                                        {"code": "pt", "name": "Portuguese", "count": 1}]
        # The spelling with capitals; in the order of their names.
        assert [(x["name"], x["count"]) for x in filters["singers"]] == [
            ("Céline Dion", 1), ("Dariush", 1), ("Googoosh", 2), ("Marília Mendonça", 1)]

        ids, filters = listed(language="fa")
        assert ids == ["new", "old", "panjereh", "pol"]  # and the one being prepared
        assert [x["name"] for x in filters["singers"]] == ["Dariush", "Googoosh"]

        ids, filters = listed(singer="googoosh")
        assert ids == ["new", "panjereh", "pol"]
        assert filters["languages"] == [{"code": "fa", "name": "Persian", "count": 2}]

        # A singer with no songs in the language is still the one chosen.
        ids, filters = listed(language="en", singer="googoosh")
        assert ids == ["new"]
        assert filters["singers"][-1] == {"key": "googoosh", "name": "Googoosh", "count": 0}

        # Searching looks only in the songs listed.
        res = c.get("/api/songs", params={"q": "pol", "language": "en"}).json()
        assert res["found"] == []
        assert c.get("/api/songs", params={"language": "xx"}).status_code == 400


def test_title_and_singer_can_be_changed(service):
    add(service, "moein", "TaranehEnterprise", "fa")
    with TestClient(server.create_app(service, start_pipeline=False)) as c:
        url = "/api/songs/moein/info"
        got = c.put(url, json={"title": " Safar ", "artist": " Moein "}).json()
        assert (got["title"], got["artist"]) == ("Safar", "Moein")
        res = c.get("/api/songs", params={"singer": "moein"}).json()
        assert [s["id"] for s in res["songs"]] == ["moein"]
        assert c.put(url, json={"title": "Safar", "artist": ""}).json()["artist"] is None
        assert c.put(url, json={"title": "  ", "artist": "Moein"}).status_code == 400
        assert c.put(url, json={"title": "Safar", "artist": 5}).status_code == 400
        assert c.put("/api/songs/nope/info", json={"title": "x"}).status_code == 404
    assert service.db.song("moein")["title"] == "Safar"


def test_the_title_and_singer_lrclib_lists_are_offered(service):
    add(service, "safar", "TaranehEnterprise", "fa")
    service.db.update_song("safar", title="Moein- Safar معین ـ سفر")
    add(service, "plain", "Mahasti", "fa")
    service.db.save_reference("safar", "lrclib", "...", " Safar ", "Moein ")
    # The video's description, found later: its title and channel are what YouTube says.
    service.db.save_reference("safar", "video", "...", "Moein- Safar", "TaranehEnterprise")
    service.db.save_reference("plain", "web", "...", "", "")  # websites don't say
    with TestClient(server.create_app(service, start_pipeline=False)) as c:
        got = c.get("/api/songs/safar").json()["suggested_info"]
        assert got == {"title": "Safar", "artist": "Moein", "source": "LRCLIB"}
        assert c.get("/api/songs/plain").json()["suggested_info"] is None
        c.put("/api/songs/safar/info", json=got)  # "Use these"
        assert c.get("/api/songs/safar").json()["suggested_info"] is None  # nothing to fix
