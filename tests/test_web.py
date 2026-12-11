"""The web player (karaoke/web.py, static/web.js, cloudflare/worker.js): the songs published to a
website and played there without the Karaoke computer."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import time
import urllib.error
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from karaoke import visuals, web
from karaoke.config import WEB_BACKGROUNDS, Settings, SettingsValidationError
from karaoke.lyrics import from_plain_text
from karaoke.server import create_app

HERE = Path(__file__).resolve().parent
STATIC = HERE.parent / "karaoke" / "static"
WORKER = HERE.parent / "karaoke" / "cloudflare" / "worker.js"


def node(mode, file, **data):
    exe = shutil.which("node")
    if exe is None:
        pytest.skip("node is not installed: cannot run the web player's JavaScript")
    out = subprocess.run([exe, str(HERE / "web_sim.js"), mode, str(file), json.dumps(data)],
                         capture_output=True, text=True, encoding="utf-8", check=True)
    return json.loads(out.stdout)


# ---------- the songs that are published ------------------------------------------------

SONGS = (  # id, title, singer, language, lyrics
    ("ocean", "Oghyanoos (Official Video) | سیاوش - اقیانوس", "Siavash", "fa",
     "تو مثل اقیانوسی\nمن مثل یک قطره"),
    ("window", "Do Panjereh", "Googoosh", "fa", "ما مثل دو تا پنجره\nرو به روی هم"),
    ("exile", "Ghorbat", "Siavash Ghomayshi", "fa", "غربت دل من\nبی تو"),
    ("night", "شب عشق", "هٔایده", "fa", "که عشق آسان نمود اول\nولی افتاد مشکل‌ها"),
    ("rose", "A Red, Red Rose", "Burns", "en",
     "O my Luve is like a red rose\nThat's newly sprung in June"),
    ("stop", "Don't Stop", None, "en", "don't stop me now\nhaving a good time"),
    ("cafe", "Café del Mar", "Energy 52", None, "la la la"),
    ("infiel", "Infiel", "Marília Mendonça", "pt", "Infiel, eu quero ver você morar num motel"),
    ("pol", "Pol", "googoosh", "fa", "پل\nپل"),
)


@pytest.fixture
def library(service, tone_mp3):
    for sid, title, artist, language, text in SONGS:
        service.db.add_song(sid, title, artist, f"/inbox/{sid}.mp3", None, True, 2.0, "ready")
        if language:
            service.db.update_song(sid, language=language, language_source="ai")
        service.db.save_lyrics(sid, from_plain_text(text).to_dict(), "human", None, None, None)
        d = service.song_dir(sid)
        d.mkdir(parents=True, exist_ok=True)
        for stem in ("instrumental.mp3", "vocals.mp3"):
            shutil.copy(tone_mp3, d / stem)
    service.db.update_song("rose", background="bars")  # an animation: kept on the web
    service.db.update_song("pol", background="original")  # its video: not
    service.db.add_song("new", "Still processing", "Ebi", "/inbox/new.mp3", None, False, 2.0,
                        "processing")
    return service


def published(svc):
    files, catalog, notices = web.songs_files(svc)
    return {f.key: f for f in files}, json.loads(catalog.data), notices


def test_only_ready_songs_are_published_without_videos_or_private_paths(library):
    files, catalog, notices = published(library)
    assert [s["id"] for s in catalog["songs"]] == [s["id"] for s in library.list_songs()
                                                     if s["status"] == "ready"]
    assert set(files) == {f"songs/{sid}.json" for sid, *_ in SONGS} | {
        f"media/{sid}/{name}" for sid, *_ in SONGS
        for name in ("instrumental.mp3", "vocals.mp3", "levels")}  # no picture in a tone
    assert notices == []
    everything = catalog | {k: json.loads(f.read()) for k, f in files.items()
                            if k.endswith(".json")}
    text = json.dumps(everything, ensure_ascii=False)
    assert "/inbox/" not in text and str(library.root) not in text  # where files are here
    assert all(not s["has_video"] for s in catalog["songs"])
    song = json.loads(files["songs/rose.json"].read())
    assert song["background"] == "bars" and song["lyrics"]["data"]["lines"]
    assert json.loads(files["songs/pol.json"].read())["background"] == "waves"  # the default
    assert [c["id"] for c in catalog["backgrounds"]] == [
        "original", "waves", "bars", "ring", "stars", "plain"]
    assert set(catalog["settings"]) == set(web.PLAYER_SETTINGS)
    assert "inbox_dir" not in catalog["settings"]


def test_a_song_without_its_music_is_left_out_and_said(library):
    (library.song_dir("cafe") / "vocals.mp3").unlink()
    files, catalog, notices = published(library)
    assert "cafe" not in {s["id"] for s in catalog["songs"]}
    assert not any("/cafe" in k for k in files)
    assert notices == ["“Café del Mar” was left out: its music or lyrics are missing. "
                       "Process it again."]


def test_the_player_gets_every_setting_it_reads():
    app = (STATIC / "app.js").read_text(encoding="utf-8")
    read = set(re.findall(r"\bcfg\.(\w+)", app)) | set(re.findall(r"\bvalues\.(\w+)", app))
    read |= set(re.findall(r"settings\.(\w+)", (STATIC / "web.js").read_text(encoding="utf-8")))
    assert read <= set(web.PLAYER_SETTINGS), read - set(web.PLAYER_SETTINGS)


def test_web_backgrounds_are_the_animations():
    assert WEB_BACKGROUNDS == visuals.STYLES


@pytest.mark.parametrize("given, kept", [
    ("", ""), ("https://karaoke.example.com/", "https://karaoke.example.com"),
    ("http://localhost:8787", "http://localhost:8787")])
def test_the_address_is_a_website_or_nothing(data_dir, given, kept):
    assert Settings().update({"web_url": given})["web_url"] == kept


@pytest.mark.parametrize("bad", ["karaoke.example.com", "https://x.com/path", "ftp://x.com"])
def test_other_addresses_are_refused(data_dir, bad):
    with pytest.raises(SettingsValidationError):
        Settings().update({"web_url": bad})


def test_pages_are_marked_and_leave_out_the_desktop_app_icons(tmp_path):
    out = tmp_path / "public"
    (out / "old").mkdir(parents=True)
    web.pages(out)
    assert '<html lang="en" data-mode="web">' in (out / "index.html").read_text(encoding="utf-8")
    assert (out / "web.js").exists() and (out / "app.js").exists()
    assert not (out / "tray-icon.png").exists() and not (out / "old").exists()
    assert '<html lang="en">' in (STATIC / "index.html").read_text(encoding="utf-8")  # untouched


# ---------- publishing ------------------------------------------------------------------

class FakeWebsite:
    """The publishing side of the Worker: keeps {key: md5}, records what it was asked."""

    def __init__(self, files=None):
        self.there = dict(files or {})
        self.calls = []
        self.host = "karaoke.example.com"

    def files(self):
        return dict(self.there)

    def put(self, f):
        self.calls.append(("put", f.key))
        self.there[f.key] = f.md5

    def delete(self, keys):
        self.calls.append(("delete", sorted(keys)))
        for k in keys:
            self.there.pop(k)


def test_publishing_sends_what_changed_the_list_last_and_removes_what_is_gone(library):
    site = FakeWebsite({"media/gone/vocals.mp3": "x", "songs/gone.json": "y"})
    first = web.publish(library, site)
    puts = [k for what, k in site.calls if what == "put"]
    assert puts[-1] == "catalog.json" and len(puts) == len(SONGS) * 4 + 1
    assert site.calls[-1] == ("delete", ["media/gone/vocals.mp3", "songs/gone.json"])
    assert first["songs"] == len(SONGS) and first["removed"] == 2

    site.calls.clear()
    assert web.publish(library, site)["sent"] == 0 and site.calls == []  # nothing changed

    library.db.save_lyrics("pol", from_plain_text("پل\nیک پل").to_dict(), "human", None, None,
                           None)
    library.delete_song("exile")
    web.publish(library, site)
    assert site.calls == [("put", "songs/pol.json"), ("put", "catalog.json"),
                          ("delete", ["media/exile/instrumental.mp3", "media/exile/levels",
                                      "media/exile/vocals.mp3", "songs/exile.json"])]


@pytest.mark.parametrize("error, says", [
    (urllib.error.HTTPError("u", 401, "Unauthorized", {}, None), "refused this computer's"),
    (urllib.error.HTTPError("u", 404, "Not Found", {}, None), "is not the web player"),
    (urllib.error.URLError("no route"), "Can't reach karaoke.example.com"),
])
def test_publishing_problems_are_explained(monkeypatch, error, says):
    def refuse(*_a, **_k):
        raise error

    monkeypatch.setattr(web.urllib.request, "urlopen", refuse)
    with pytest.raises(web.WebError, match=says):
        web.Website("https://karaoke.example.com", "k", 5).files()


def test_the_key_is_made_once_and_kept_private(tmp_path):
    key = web.publish_key(tmp_path)
    assert len(key) >= 40 and web.publish_key(tmp_path) == key
    if os.name != "nt":  # Windows has no such permissions; the home folder is the user's own
        assert (tmp_path / web.KEY_FILE).stat().st_mode & 0o077 == 0


def test_settings_page_publishes_in_the_background(library, monkeypatch):
    site = FakeWebsite()
    monkeypatch.setattr(web, "Website", lambda *a: site)
    with TestClient(create_app(library, start_pipeline=False)) as c:
        assert c.post("/api/web/publish").status_code == 503  # no address yet
        library.settings.update({"web_url": "https://karaoke.example.com"})
        assert c.post("/api/web/publish").json()["state"] == "publishing"
        for _ in range(200):
            status = c.get("/api/web").json()
            if status["state"] != "publishing":
                break
            time.sleep(0.02)
    assert status["state"] == "done" and status["songs"] == len(SONGS)
    assert status["url"] == "https://karaoke.example.com"
    assert ("put", "catalog.json") in site.calls


# ---------- the pages on the website: static/web.js answers as the server would --------

def website(svc):
    files, catalog, _ = published(svc)
    return {"/catalog.json": catalog} | {
        f"/{k}": json.loads(f.read()) for k, f in files.items() if k.endswith(".json")}


QUERIES = ["gho", "SIAVASH", "siavash ghorbat", "anoos", "dont", "don’t", "cafe", "do panj",
           "غربت", "پنجره", "گوگوش", "hayedeh", "eshgh", "oqyanus", "panjare", "gogosh",
           "qorbat", "اقيانوس", "newly sprung", "عشق آسان", "نمود اول ولی", "red rose",
           "voce morar", "  ?! ", "pol", "zz",
           "pon",  # sounds like the start of Panjereh, but too short to be it
           "كه عشق آسان"]  # Arabic letters on the keyboard, in the lyrics


@pytest.mark.parametrize("params", [{}, {"language": "fa"}, {"singer": "googoosh"},
                                    {"language": "en", "singer": "googoosh"}])
def test_the_web_finds_and_filters_the_songs_as_the_computer_does(library, params):
    with TestClient(create_app(library, start_pipeline=False)) as c:
        want = [c.get("/api/songs", params=params | {"q": q}).json() for q in QUERIES]
    calls = [[f"/api/songs?{'&'.join(f'{k}={v}' for k, v in (params | {'q': q}).items())}"]
             for q in QUERIES]
    got = node("answer", STATIC / "web.js", files=website(library), calls=calls)["out"]
    for q, w, g in zip(QUERIES, want, got, strict=True):
        g = g["ok"]
        ready = [s["id"] for s in w["songs"] if s["status"] == "ready"]
        assert [s["id"] for s in g["songs"]] == ready, q
        assert g["found"] == w["found"], q
        assert g["filters"] == w["filters"], q


def test_the_web_answers_for_a_song_and_keeps_this_viewers_choices(library):
    got = node("answer", STATIC / "web.js", files=website(library), calls=[
        ["/api/songs/rose"],
        ["/api/songs/rose/offset", {"method": "PUT", "json": {"offset_ms": 300}}],
        ["/api/songs/rose/background", {"method": "PUT", "json": {"background": "stars"}}],
        ["/api/songs/rose"],
        ["/api/backgrounds?song_id=pol"],
        ["/api/songs/pol/background",
         {"method": "PUT", "json": {"background": "ring", "for_all": True}}],
        ["/api/songs/rose"],
        ["/api/songs/nope"],
        ["/api/songs/rose", {"method": "DELETE"}],
        ["/api/settings"],
    ])
    out = got["out"]
    first = out[0]["ok"]
    assert first["title"] == "A Red, Red Rose" and first["offset_ms"] == 0
    assert first["background_now"]["id"] == "bars" and first["background_now"]["kind"] == "visual"
    assert out[3]["ok"]["offset_ms"] == 300 and out[3]["ok"]["background_now"]["id"] == "stars"
    assert out[4]["ok"]["now"] == "waves" and not out[4]["ok"]["own"]
    assert out[6]["ok"]["background_now"]["id"] == "ring"  # for all songs, also those with one
    assert out[7] == {"error": "This song is not on this website.", "status": 404}
    assert out[8]["status"] == 405
    assert out[9]["ok"]["values"]["skip_intro"] is True
    assert got["asked"].count("/catalog.json") == 1 and got["asked"].count("/songs/rose.json") == 1
    assert set(got["storage"]) == {"karaoke.web.offsets", "karaoke.web.backgrounds"}


def test_the_web_says_when_it_cant_load_or_remember(library):
    got = node("answer", STATIC / "web.js", files={}, offline=True, calls=[["/api/songs"]])
    assert got["out"] == [{"error": "Can't load the songs. Check the internet connection.",
                           "status": None}]
    got = node("answer", STATIC / "web.js", files=website(library), noStorage=True, calls=[
        ["/api/songs/rose"],
        ["/api/songs/rose/offset", {"method": "PUT", "json": {"offset_ms": 300}}]])
    assert got["out"][0]["ok"]["offset_ms"] == 0  # what was published
    assert "doesn't let the page remember" in got["out"][1]["error"]


# ---------- the Worker ------------------------------------------------------------------

def worker(**data):
    return node("worker", WORKER, **data)


def test_the_worker_serves_the_songs_files(tmp_path):
    got = worker(objects={"media/ab12/vocals.mp3": "0123456789"}, requests=[
        {"path": "/media/ab12/vocals.mp3"},
        {"path": "/media/ab12/vocals.mp3", "headers": {"Range": "bytes=2-5"}},
        {"path": "/media/ab12/vocals.mp3", "headers": {"Range": "bytes=-3"}},
        {"path": "/media/ab12/vocals.mp3", "headers": {"Range": "bytes=20-"}},
        {"path": "/media/ab12/source"}, {"path": "/media/../secret"}, {"path": "/songs/x.json"},
        {"path": "/media/ab12/vocals.mp3", "method": "DELETE"},
    ])
    full, part, tail, past, *missing, delete = got["out"]
    assert full["status"] == 200 and full["body"] == "0123456789"
    assert full["headers"]["content-type"] == "audio/mpeg"
    assert full["headers"]["cache-control"] == "no-cache" and full["headers"]["etag"]
    assert (part["status"], part["body"], part["headers"]["content-range"]) == (
        206, "2345", "bytes 2-5/10")
    assert (tail["status"], tail["body"]) == (206, "789")
    assert past["status"] == 416 and past["headers"]["content-range"] == "bytes */10"
    assert [m["status"] for m in missing] == [404, 404, 404]
    assert delete["status"] == 405 and got["keys"] == ["media/ab12/vocals.mp3"]
    etag = full["headers"]["etag"]
    again = worker(objects={"media/ab12/vocals.mp3": "0123456789"}, requests=[
        {"path": "/media/ab12/vocals.mp3", "headers": {"If-None-Match": etag}}])["out"][0]
    assert again["status"] == 304 and again["body"] == ""


def test_only_the_key_publishes():
    put = {"path": "/_publish/songs/ab12.json", "method": "PUT", "body": '{"a":1}',
           "md5": "auto", "headers": {"Content-Type": "application/json"}}
    got = worker(key="sekret", requests=[
        put, put | {"headers": {"Authorization": "Bearer wrong"}},
        {"path": "/_publish", "headers": {"Authorization": "Bearer sekretX"}}])
    assert [r["status"] for r in got["out"]] == [401, 401, 401] and got["keys"] == []
    got = worker(requests=[put | {"headers": {"Authorization": "Bearer sekret"}}])
    assert got["out"][0]["status"] == 503  # no key set on the website: nobody can


def test_publishing_puts_lists_and_deletes():
    auth = {"Authorization": "Bearer sekret"}
    got = worker(key="sekret", objects={"media/old1/vocals.mp3": "x", "media/old1/levels": "y",
                                        "songs/old1.json": "{}"}, requests=[
        {"path": "/_publish/songs/ab12.json", "method": "PUT", "body": '{"a":1}', "md5": "auto",
         "headers": auth | {"Content-Type": "application/json"}},
        {"path": "/_publish/songs/ab12.json", "method": "PUT", "body": '{"a":1}',
         "headers": auth | {"X-Content-MD5": "0" * 32}},  # arrived damaged
        {"path": "/_publish/index.html", "method": "PUT", "body": "<p>", "md5": "auto",
         "headers": auth},
        {"path": "/_publish", "headers": auth},
        {"path": "/_publish/delete", "method": "POST", "headers": auth,
         "body": json.dumps({"keys": ["media/old1/vocals.mp3", "songs/old1.json"]})},
        {"path": "/songs/ab12.json"},
    ])
    saved, damaged, page, listed, deleted, served = got["out"]
    assert saved["status"] == 200 and damaged["status"] == 400 and page["status"] == 400
    files = json.loads(listed["body"])["files"]
    assert set(files) == {"media/old1/levels", "media/old1/vocals.mp3", "songs/ab12.json",
                          "songs/old1.json"}  # every page of the list
    assert files["songs/ab12.json"] == hashlib.md5(b'{"a":1}').hexdigest()
    assert all(c["include"] == ["customMetadata"] for c in got["listCalls"])
    assert len(got["listCalls"]) == 2
    assert deleted["status"] == 200 and got["keys"] == ["media/old1/levels", "songs/ab12.json"]
    assert served["body"] == '{"a":1}' and served["headers"]["content-type"] == "application/json"
