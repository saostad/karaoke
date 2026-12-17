"""Singers' pictures: looked up once on Wikipedia, then Deezer; shown for songs with none."""

import io
import json
import urllib.error

from fastapi.testclient import TestClient
from PIL import Image

from karaoke import server, singers, web
from karaoke.service import singer_key


def add(service, sid, artist):
    service.db.add_song(sid, sid, artist, f"/{sid}.mp3", None, False, 60.0, "ready")
    service.db.update_song(sid, language="fa", language_source="ai")


def jpeg(color="red") -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (900, 600), color).save(out, "JPEG")
    return out.getvalue()


def wiki(description, image="https://upload.wikimedia.org/wikipedia/commons/a/ab/X.jpg",
         kind="standard"):
    return json.dumps({"type": kind, "description": description, "extract": "",
                       "thumbnail": {"source": image} if image else None,
                       "content_urls": {"desktop": {"page": "https://en.wikipedia.org/wiki/X"}}
                       }).encode()


class Web:
    """The websites, as answers by address; an address not listed is a 404."""

    def __init__(self, answers):
        self.answers, self.asked = answers, []

    def __call__(self, url):
        self.asked.append(url)
        for start, answer in self.answers.items():  # a Wikipedia page: its whole address
            if url == start or not start.startswith(WIKI) and url.startswith(start):
                if isinstance(answer, Exception):
                    raise answer
                return answer
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)


WIKI = "https://en.wikipedia.org/api/rest_v1/page/summary/"
DEEZER = "https://api.deezer.com/search/artist"


def finder(service, answers):
    return singers.Finder(service, get=Web(answers), pause=lambda _s: None)


def test_wikipedia_first_and_only_a_page_about_a_singer():
    get = Web({WIKI + "Dariush_%28singer%29": wiki("Iranian singer"),
               WIKI + "Dariush": wiki("Persian king", image="https://upload.wikimedia.org/k.jpg")})
    found = singers.from_wikipedia("Dariush", get)
    assert found and found.free and found.source == "wikipedia"
    assert get.asked[:2] == [WIKI + "Dariush", WIKI + "Dariush_%28singer%29"]
    # A picture kept on Wikipedia itself (not Commons) may not be shared.
    local = Web({WIKI + "Ebi": wiki("Iranian singer",
                                    image="https://upload.wikimedia.org/wikipedia/en/e/e1/E.jpg")})
    assert not singers.from_wikipedia("Ebi", local).free
    assert singers.from_wikipedia("Nobody", Web({})) is None
    assert singers.from_wikipedia("Andy", Web({WIKI + "Andy": wiki("", kind="disambiguation")})) \
        is None


def test_deezer_only_for_exactly_that_name():
    answer = {"data": [
        {"name": "Andy Williams", "picture_big": "https://cdn-images.dzcdn.net/a.jpg",
         "nb_fan": 900000},
        {"name": "ANDY", "picture_big": "https://cdn-images.dzcdn.net/images/artist//500.jpg",
         "nb_fan": 5},  # Deezer's grey picture: none
        {"name": "Andy", "picture_big": "https://cdn-images.dzcdn.net/b.jpg", "nb_fan": 10},
        {"name": "andy", "picture_big": "https://cdn-images.dzcdn.net/c.jpg", "nb_fan": 300}]}
    get = Web({DEEZER: json.dumps(answer).encode()})
    found = singers.from_deezer("Andy", singer_key("Andy"), get, singer_key)
    assert found.url == "https://cdn-images.dzcdn.net/c.jpg" and not found.free
    get = Web({DEEZER: json.dumps({"data": answer["data"][:1]}).encode()})
    assert singers.from_deezer("Andy", singer_key("Andy"), get, singer_key) is None


def test_the_finder_keeps_a_small_picture_and_songs_show_it(service):
    add(service, "s1", "Googoosh [www.IranMusic.Me]")
    add(service, "s2", "Googoosh")
    add(service, "s3", "Unknown Band")
    f = finder(service, {WIKI + "Googoosh": wiki("Iranian singer"),
                         "https://upload.wikimedia.org/": jpeg(),
                         DEEZER: b'{"data": []}'})
    assert f.tick() == 2
    pics = service.db.singers()
    pic = pics[singer_key("Googoosh")]
    assert pic["source"] == "wikipedia" and pic["free"]
    with Image.open(service.singers_dir / pic["picture"]) as im:
        assert max(im.size) == singers.SIDE
    assert pics[singer_key("Unknown Band")]["picture"] is None  # looked for, not found
    assert f.tick() == 0  # not again for a while

    with TestClient(server.create_app(service, start_pipeline=False)) as c:
        got = c.get("/api/songs").json()
        url = f"/singers/{pic['picture']}"
        assert {s["id"]: s.get("singer_picture") for s in got["songs"]} == \
            {"s1": url, "s2": url, "s3": None}
        assert {x["name"]: x.get("picture") for x in got["filters"]["singers"]} == \
            {"Googoosh": url, "Unknown Band": None}
        assert c.get(url).content[:2] == b"\xff\xd8"
        assert c.get("/singers/..%2Fkaraoke.db").status_code == 404
        assert c.get("/api/songs/s1").json()["singer"]["picture"] == url


def test_offline_it_tries_again_later(service):
    add(service, "s1", "Ebi")
    f = finder(service, {"https://en.wikipedia.org/": urllib.error.URLError("no internet")})
    assert f.tick() == 0
    assert service.db.singers() == {}


def test_a_picture_that_is_refused_now_does_not_hold_up_the_others(service):
    add(service, "s1", "Ebi")
    add(service, "s2", "Ebi")
    add(service, "s3", "Moein")
    busy = urllib.error.HTTPError("x", 429, "Too Many Requests", None, None)
    f = finder(service, {WIKI + "Ebi": wiki("singer", image="https://upload.wikimedia.org/e.jpg"),
                         WIKI + "Moein": wiki("singer"),
                         "https://upload.wikimedia.org/e.jpg": busy,
                         "https://upload.wikimedia.org/": jpeg()})
    assert f.tick() == 1
    assert set(service.db.singers()) == {singer_key("Moein")}  # Ebi: the next time


def test_not_this_singer_and_your_own_picture(service):
    add(service, "s1", "Moein")
    finder(service, {WIKI + "Moein": wiki("Iranian singer"),
                     "https://upload.wikimedia.org/": jpeg()}).tick()
    key = singer_key("Moein")
    first = service.db.singers()[key]["picture"]
    with TestClient(server.create_app(service, start_pipeline=False)) as c:
        gone = c.delete(f"/api/singers/{key}/picture?name=Moein").json()
        assert gone["picture"] is None and gone["refused"]
        assert not (service.singers_dir / first).exists()
        assert service.singers_to_look_up(0) == []  # not looked up again
        own = c.put(f"/api/singers/{key}/picture?name=Moein",
                    files={"file": ("me.png", jpeg("blue"), "image/png")}).json()
        assert own["source"] == "own" and own["free"] and own["picture"].startswith("/singers/")
        bad = c.put(f"/api/singers/{key}/picture", files={"file": ("x.txt", b"hello")})
        assert bad.status_code == 400


def test_the_web_player_gets_only_pictures_anyone_may_share(service, monkeypatch):
    add(service, "s1", "Ebi")
    add(service, "s2", "Sasy")
    for sid in ("s1", "s2"):
        service.db.save_lyrics(sid, {"lines": []}, "human", None, None, None)
        d = service.song_dir(sid)
        d.mkdir(parents=True, exist_ok=True)
        for name in ("instrumental.mp3", "vocals.mp3"):
            (d / name).write_bytes(b"x")
    monkeypatch.setattr(service, "levels", lambda sid: service.song_dir(sid) / "vocals.mp3")
    service.singers_dir.mkdir()
    for name, pic, free in (("Ebi", "aaaaaaaaaaaa-000001.jpg", True),
                            ("Sasy", "bbbbbbbbbbbb-000002.jpg", False)):
        (service.singers_dir / pic).write_bytes(jpeg())
        service.db.found_singer(singer_key(name), name, pic, "x", None, free)

    def published():
        files, catalog, _ = web.songs_files(service)
        cat = json.loads(catalog.data)
        assert all(s["cover"] for s in cat["songs"])
        return ({f.key for f in files if f.key.startswith("singers/")},
                {s["id"]: s.get("singer_picture") for s in cat["songs"]})

    mark = web.library_mark(service)
    assert published() == ({"singers/aaaaaaaaaaaa-000001.jpg"},
                           {"s1": "/singers/aaaaaaaaaaaa-000001.jpg", "s2": None})
    service.settings.update({"web_all_singer_pictures": True})
    assert web.library_mark(service) != mark
    assert published()[0] == {"singers/aaaaaaaaaaaa-000001.jpg", "singers/bbbbbbbbbbbb-000002.jpg"}
