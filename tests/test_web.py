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
    service.db.update_song("rose", background="glow")  # an animation: kept on the web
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
    assert all(s["source_video"] and not s["has_video"] for s in catalog["songs"])
    song = json.loads(files["songs/rose.json"].read())
    assert song["background"] == "glow" and song["lyrics"]["data"]["lines"]
    assert json.loads(files["songs/pol.json"].read())["background"] == "aurora"  # the default
    assert [c["id"] for c in catalog["backgrounds"]] == [
        "original", "aurora", "glow", "pulse", "stars", "plain"]
    assert set(catalog["settings"]) == set(web.PLAYER_SETTINGS)
    assert "inbox_dir" not in catalog["settings"]
    # The Android app streams and caches by each file's MD5 (= its ETag on the website).
    rose = next(s for s in catalog["songs"] if s["id"] == "rose")
    assert rose["md5"] == {"instrumental.mp3": files["media/rose/instrumental.mp3"].md5,
                           "vocals.mp3": files["media/rose/vocals.mp3"].md5,
                           "song.json": files["songs/rose.json"].md5}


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


def test_car_resumption_setting_published_without_listening_history(library):
    key = "car_resume_radio"
    assert library.settings[key] is False
    before = web.library_mark(library)
    with TestClient(create_app(library, start_pipeline=False)) as client:
        response = client.put("/api/settings", json={key: True})
        assert response.status_code == 200 and response.json()["values"][key] is True
    assert web.library_mark(library) != before
    assert Settings(library.settings.path)[key] is True
    assert published(library)[1]["settings"][key] is True


def test_car_layout_validated_persisted_and_published(library):
    import xml.etree.ElementTree as ET

    key = "car_home_layout"
    field = next(f for f in Settings.schema() if f["key"] == key)
    default = field["default"]
    android = HERE.parent / "tv-app/app/src/main/res/values/config.xml"
    assert ET.parse(android).findtext(f"string[@name='{key}']") == default
    before = web.library_mark(library)
    quick, rest = default.split(" picks: ")
    picks, browse = rest.split(" browse: ")
    order = f"picks: {picks} {quick} browse: {browse}".replace(
        "action:radio action:dj", "action:dj action:radio")
    with TestClient(create_app(library, start_pipeline=False)) as client:
        saved = client.put("/api/settings", json={key: order})
        assert saved.status_code == 200 and saved.json()["values"][key] == order
        assert web.library_mark(library) != before
        for invalid in ("", None, 123, order + " action:radio", order + " private",
                        order.replace("pick1", "pick2"), order.replace("picks: ", ""),
                        order.replace("picks: pick1", "pick1 picks:")):
            response = client.put("/api/settings", json={key: invalid})
            assert response.status_code == 400 and key in response.json()["fields"]
        assert client.get("/api/settings").json()["values"][key] == order
    assert Settings(library.settings.path)[key] == order
    assert published(library)[1]["settings"][key] == order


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
    assert (out / "home.js").exists()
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


def test_a_failed_radio_upload_keeps_the_previous_catalog_and_clips(library, monkeypatch):
    previous = {"catalog.json": "old", "radio/old.mp3": "old"}
    site = FakeWebsite(previous.copy())
    uploads = [web.File(f"radio/{name}.mp3", "audio/mpeg", data=b"clip")
               for name in ("first", "second")]
    catalog = web.File("catalog.json", "application/json", data=b'{"songs":[]}')
    monkeypatch.setattr(web, "songs_files", lambda *_: (uploads, catalog, []))
    put = site.put

    def fail_second(f):
        if f is uploads[1]:
            raise web.WebError("upload interrupted")
        put(f)

    monkeypatch.setattr(site, "put", fail_second)
    with pytest.raises(web.WebError, match="interrupted"):
        web.publish(library, site)
    assert previous.items() <= site.there.items()
    monkeypatch.setattr(site, "put", put)
    progress = []
    web.publish(library, site, lambda *step: progress.append(step))
    assert site.calls[-2:] == [("put", "catalog.json"), ("delete", ["radio/old.mp3"])]
    assert site.there == {f.key: f.md5 for f in [*uploads, catalog]}
    assert progress[-1][0] == progress[-1][1] > 0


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


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_new_and_changed_songs_are_published_by_themselves_once_settled(library, monkeypatch):
    site = FakeWebsite()
    monkeypatch.setattr(web, "Website", lambda *a: site)
    library.settings.update({"web_url": "https://karaoke.example.com"})
    auto = web.AutoPublisher(web.Publisher(library))
    assert library.settings["web_auto_publish"] is True  # on unless turned off
    assert [auto.tick(), site.calls] == [None, []]  # first look: maybe still changing
    assert auto.tick() is True and ("put", "catalog.json") in site.calls
    assert auto.web.status["by"] == "auto" and auto.web.status["songs"] == len(SONGS)
    site.calls.clear()
    assert [auto.tick(), auto.tick(), site.calls] == [None, None, []]  # nothing new: no calls

    library.db.save_lyrics("pol", from_plain_text("پل\nیک پل").to_dict(), "human", None, None,
                           None)
    assert auto.tick() is None  # changed just now: wait one more look
    assert auto.tick() is True and site.calls == [("put", "songs/pol.json"),
                                                  ("put", "catalog.json")]
    site.calls.clear()
    library.delete_song("exile")
    library.settings.update({"web_background": "glow"})  # the website reads it too
    auto.tick()
    auto.tick()
    assert ("put", "catalog.json") in site.calls and site.calls[-1][0] == "delete"

    site.calls.clear()
    library.settings.update({"web_auto_publish": False})
    library.db.update_song("rose", title="A Red Rose")
    assert [auto.tick(), auto.tick(), site.calls] == [None, None, []]  # turned off


def test_newly_ready_track_is_analysed_and_scheduled_by_auto_publish(library, monkeypatch):
    from karaoke import radio

    site, catalogs = FakeWebsite(), []
    put = site.put

    def capture(file):
        if file.key == "catalog.json":
            catalogs.append(json.loads(file.read()))
        put(file)

    monkeypatch.setattr(site, "put", capture)
    monkeypatch.setattr(web, "Website", lambda *a: site)
    library.settings.update({"web_url": "https://karaoke.example.com"})
    auto = web.AutoPublisher(web.Publisher(library))
    assert auto.tick() is None and auto.tick() is True
    assert "new" not in catalogs[0]["radio"]["songs"]
    d = library.song_dir("new")
    d.mkdir(exist_ok=True)
    for stem in ("instrumental.mp3", "vocals.mp3"):
        shutil.copy(library.song_dir("pol") / stem, d / stem)
    library.db.save_lyrics("new", from_plain_text("سلام").to_dict(), "human", None, None, None)
    library.db.update_song("new", status="ready", language="fa")
    assert auto.tick() is None and auto.tick() is True
    assert len(catalogs) == 2 and (d / "levels.bin").is_file()
    station = catalogs[1]["radio"]
    assert any("new" in slot["ids"] for slot in station["schedule"])
    assert radio.manifest(library)["schedule"] == station["schedule"]


def test_publishing_by_itself_says_why_it_failed_and_tries_again_later(library, monkeypatch):
    site, down = FakeWebsite(), [True]

    def files():
        if down[0]:
            raise web.WebError("Can't reach karaoke.example.com.")
        return dict(site.there)

    site.files = files
    monkeypatch.setattr(web, "Website", lambda *a: site)
    library.settings.update({"web_url": "https://karaoke.example.com",
                             "web_auto_publish_retry_seconds": 600})
    clock = Clock()
    auto = web.AutoPublisher(web.Publisher(library), clock)
    auto.tick()
    assert auto.tick() is False
    assert auto.web.info() | {"finished": 0} == {
        "state": "error", "by": "auto", "error": "Can't reach karaoke.example.com.",
        "finished": 0, "url": "https://karaoke.example.com", "auto": True}
    clock.now += 599
    down[0] = False
    assert auto.tick() is None and site.calls == []  # waits before trying again
    clock.now += 1
    assert auto.tick() is True and ("put", "catalog.json") in site.calls


def test_publishing_by_hand_counts_and_one_at_a_time(library, monkeypatch):
    site = FakeWebsite()
    monkeypatch.setattr(web, "Website", lambda *a: site)
    library.settings.update({"web_url": "https://karaoke.example.com"})
    auto = web.AutoPublisher(web.Publisher(library))
    auto.tick()
    assert auto.web.publish_now("you") is True  # as Publish on the Settings page
    site.calls.clear()
    assert [auto.tick(), auto.tick(), site.calls] == [None, None, []]  # already published
    library.db.update_song("rose", title="A Red Rose")
    auto.tick()
    auto.web.status = {"state": "publishing", "by": "you"}  # Publish was pressed meanwhile
    assert auto.tick() is None and site.calls == []


def test_the_songs_page_says_when_publishing_failed(library, monkeypatch):
    def unreachable(*_a):
        raise web.WebError("Can't reach karaoke.example.com.")

    monkeypatch.setattr(web, "Website", unreachable)
    library.settings.update({"web_url": "https://karaoke.example.com"})
    with TestClient(create_app(library, start_pipeline=False)) as c:
        assert c.get("/api/songs").json()["web_error"] is None
        c.post("/api/web/publish")
        for _ in range(200):
            if c.get("/api/web").json()["state"] != "publishing":
                break
            time.sleep(0.02)
        assert c.get("/api/songs").json()["web_error"] == "Can't reach karaoke.example.com."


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
         {"method": "PUT", "json": {"background": "pulse", "for_all": True}}],
        ["/api/songs/rose"],
        ["/api/songs/nope"],
        ["/api/songs/rose", {"method": "DELETE"}],
        ["/api/settings"],
    ])
    out = got["out"]
    first = out[0]["ok"]
    assert first["title"] == "A Red, Red Rose" and first["offset_ms"] == 0
    assert first["background_now"]["id"] == "glow" and first["background_now"]["kind"] == "visual"
    assert out[3]["ok"]["offset_ms"] == 300 and out[3]["ok"]["background_now"]["id"] == "stars"
    assert out[4]["ok"]["now"] == "aurora" and not out[4]["ok"]["own"]
    assert out[6]["ok"]["background_now"]["id"] == "pulse"  # for all songs, also those with one
    assert out[7] == {"error": "This song is not on this website.", "status": 404}
    assert out[8]["status"] == 405
    assert out[9]["ok"]["values"]["skip_intro"] is True
    assert got["asked"].count("/catalog.json") == 1 and got["asked"].count("/songs/rose.json") == 1
    assert set(got["storage"]) == {"karaoke.web.offsets", "karaoke.web.backgrounds"}


def test_the_web_picks_random_animations_on_play(library):
    got = node("answer", STATIC / "web.js", files=website(library), calls=[
        ["/api/songs/pol?play=1"],
        ["/api/backgrounds?song_id=pol"],
        ["/api/songs/pol?play=1"],
        ["/api/songs/rose?play=1"],  # has its own animation ("glow"): kept
        ["/api/songs/pol/background", {"method": "PUT", "json": {"background": "plain"}}],
        ["/api/songs/pol?play=1"],
    ])
    out = got["out"]
    first = out[0]["ok"]["background_now"]["id"]
    assert first in visuals.STYLES
    assert out[1]["ok"]["now"] == first
    second = out[2]["ok"]["background_now"]["id"]
    assert second in visuals.STYLES and second != first
    assert out[3]["ok"]["background_now"]["id"] == "glow"
    assert out[5]["ok"]["background_now"]["id"] == "plain"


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


def test_the_singers_pictures_are_published_and_served():
    auth = {"Authorization": "Bearer sekret"}
    pic = "singers/0123456789ab-a1b2c3.jpg"  # as karaoke/singers.py names them
    put = {"method": "PUT", "body": "jpeg", "md5": "auto",
           "headers": auth | {"Content-Type": "image/jpeg"}}
    got = worker(key="sekret", requests=[
        put | {"path": f"/_publish/{pic}"},
        put | {"path": "/_publish/singers/someone.jpg"}, put | {"path": "/_publish/singers/x.png"},
        {"path": f"/{pic}"},
    ])
    saved, *refused, served = got["out"]
    assert saved["status"] == 200 and [r["status"] for r in refused] == [400, 400]
    assert got["keys"] == [pic]
    assert served["status"] == 200 and served["body"] == "jpeg"
    assert served["headers"]["content-type"] == "image/jpeg"


def test_what_publishing_sends_the_website_takes(library):
    """Every file web.py publishes has a name the website (worker.js) accepts."""
    files, catalog, _ = web.songs_files(library)
    published = re.search(r"const PUBLISHED = /(.+)/;", WORKER.read_text(encoding="utf-8")).group(1)
    pattern = re.compile(published.replace("\\/", "/"))
    assert [f.key for f in [*files, catalog] if not pattern.fullmatch(f.key)] == []


# ---------- the radio -------------------------------------------------------------------

HERE_NOW = {"latitude": "34.0522", "longitude": "-118.2437", "country": "US"}


def test_the_weather_where_the_listener_is():
    now = {"temperature_2m": 71.6, "weather_code": 63, "is_day": 1}
    got = worker(weather=[200, {"current": now}], requests=[
        {"path": "/weather", "cf": HERE_NOW}, {"path": "/weather", "cf": HERE_NOW},
        {"path": "/weather", "cf": {"country": "US"}}])
    rain, again, unknown = got["out"]
    assert json.loads(rain["body"]) == {"sky": "rain", "temp": 72, "unit": "fahrenheit"}
    assert again["body"] == rain["body"] and unknown["status"] == 404
    asked, = got["fetched"]  # the second answer was kept
    assert asked["timed"] and asked["weather"]["temperature_unit"] == "fahrenheit"
    assert (asked["weather"]["latitude"], asked["weather"]["longitude"]) == ("34.1", "-118.2")


@pytest.mark.parametrize("answer", ["offline", [500, {}], [200, {"current": {}}]])
def test_no_weather_is_an_error_not_made_up(answer):
    got = worker(weather=answer, requests=[{"path": "/weather", "cf": HERE_NOW}])
    assert got["out"][0]["status"] == 502
    assert [x["message"] for x in got["logs"] if x["level"] == "error"] == ["no weather"]


def test_the_website_keeps_the_presenters_clips_for_good():
    got = worker(objects={"radio/0123456789abcdef.mp3": "x"},
                 requests=[{"path": "/radio/0123456789abcdef.mp3"}, {"path": "/radio/x.mp3"}])
    assert "immutable" in got["out"][0]["headers"]["cache-control"]
    assert got["out"][1]["status"] == 404


# ---------- song requests ---------------------------------------------------------------

def test_the_list_carries_the_request_rules_and_each_songs_video(library):
    library.db.update_song("rose", source_url=web.WATCH + "AAAAAAAAAAA")
    library.db.update_song("cafe", source_url="https://vimeo.com/123")
    library.settings.update({"web_requests": False, "web_requests_max": 7,
                             "web_request_text_max": 50, "web_request_check_seconds": 2.5})
    _, catalog, _ = published(library)
    assert catalog["requests"] == {"on": False, "max": 7, "text_max": 50, "check_seconds": 2.5}
    videos = {s["id"]: s["youtube"] for s in catalog["songs"]}
    assert videos["rose"] == "AAAAAAAAAAA" and videos["cafe"] is None and videos["pol"] is None


CATALOG = {"songs": [{"id": "rose", "title": "A Red, Red Rose", "youtube": "AAAAAAAAAAA"}],
           "requests": {"on": True, "max": 4, "text_max": 10, "check_seconds": 1}}
AUTH = {"Authorization": "Bearer sekret"}


def ask(url, name="", note=""):
    return {"path": "/requests", "method": "POST", "body": json.dumps(
        {"url": url, "name": name, "note": note}), "headers": {"Content-Type": "application/json"}}


def test_visitors_ask_for_songs_by_their_youtube_links():
    got = worker(key="sekret", objects={"catalog.json": json.dumps(CATALOG)}, youtube={
        "BBBBBBBBBBB": [200, {"title": "Gole Sangam", "author_name": "Googoosh - Topic"}],
        "CCCCCCCCCCC": [401, "Unauthorized"],
        "DDDDDDDDDDD": [404, "Not Found"],
        "EEEEEEEEEEE": "offline",
    }, requests=[
        ask("hello"), ask("https://vimeo.com/123"),
        ask("https://www.youtube.com/playlist?list=PL123"),
        ask("https://www.youtube.com/@googoosh"),
        ask("https://youtu.be/AAAAAAAAAAA?si=x"),  # published already
        ask("Gole Sangam https://youtu.be/BBBBBBBBBBB?si=share", "Sara", "please!"),
        ask("https://www.youtube.com/watch?v=BBBBBBBBBBB", "x" * 11),
        ask("https://m.youtube.com/watch?v=CCCCCCCCCCC&t=4"),
        ask("https://www.youtube.com/shorts/DDDDDDDDDDD"),
        ask("https://music.youtube.com/watch?v=EEEEEEEEEEE", "دنا", "یک پیام"),
        {"path": "/requests"},
        {"path": "/requests/BBBBBBBBBBB"},
        {"path": "/_publish", "headers": AUTH},
        {"path": "/_publish/requests", "headers": AUTH},
        {"path": "/_publish/requests"},
    ])
    out = got["out"]
    errors = [json.loads(r["body"])["error"] for r in out[:4]]
    assert [r["status"] for r in out[:4]] == [400] * 4
    assert "not a link" in errors[0] and "not a YouTube link" in errors[1]
    assert "playlist" in errors[2] and "not for a video" in errors[3]
    assert json.loads(out[4]["body"]) == {
        "video": "AAAAAAAAAAA", "already": {"id": "rose", "title": "A Red, Red Rose"}}
    assert out[5]["status"] == 201 and json.loads(out[5]["body"])["title"] == "Gole Sangam"
    assert out[6]["status"] == 400 and "at most 10 letters" in out[6]["body"]
    assert out[7]["status"] == 201 and json.loads(out[7]["body"])["title"] is None
    assert out[8]["status"] == 404 and "can't be found on YouTube" in out[8]["body"]
    assert out[9]["status"] == 201
    assert [r["status"] for r in out[10:12]] == [405, 404]  # nobody else reads the requests
    assert not any(k.startswith("requests/") for k in json.loads(out[12]["body"])["files"])
    listed = sorted(json.loads(out[13]["body"])["requests"], key=lambda r: r["video"])
    assert [r["video"] for r in listed] == ["BBBBBBBBBBB", "CCCCCCCCCCC", "EEEEEEEEEEE"]
    first = listed[0]
    assert {k: first[k] for k in ("url", "title", "channel", "name", "note")} == {
        "url": "https://www.youtube.com/watch?v=BBBBBBBBBBB", "title": "Gole Sangam",
        "channel": "Googoosh - Topic", "name": "Sara", "note": "please!"}
    assert "unchecked" not in first and "error 401" in listed[1]["unchecked"]
    assert "did not answer" in listed[2]["unchecked"] and listed[2]["name"] == "دنا"
    assert out[14]["status"] == 401
    assert {f["video"] for f in got["fetched"]} == {
        "BBBBBBBBBBB", "CCCCCCCCCCC", "DDDDDDDDDDD", "EEEEEEEEEEE"}
    assert all(f["timed"] and f["format"] == "json" for f in got["fetched"])
    assert all(json.loads(v["meta"]["request"]) == v["body"] for v in got["stored"].values())
    fallbacks = [x for x in got["logs"] if x.get("fallback")]
    assert [(x["level"], x["video"]) for x in fallbacks] == [
        ("warn", "CCCCCCCCCCC"), ("warn", "EEEEEEEEEEE")]


def test_requests_stop_when_full_or_off_and_are_dismissed_by_video():
    full = worker(key="sekret", objects={"catalog.json": json.dumps(CATALOG)},
                  youtube={v * 11: [200, {"title": v}] for v in "BCDEF"},
                  requests=[ask(f"https://youtu.be/{v * 11}") for v in "BCBDE"] + [
                      {"path": "/_publish/requests/delete", "method": "POST", "headers": AUTH,
                       "body": json.dumps({"videos": ["BBBBBBBBBBB"]})},
                      ask("https://youtu.be/FFFFFFFFFFF"),
                      {"path": "/_publish/requests/delete", "method": "POST", "headers": AUTH,
                       "body": json.dumps({"videos": ["../catalog.json"]})}])
    statuses = [r["status"] for r in full["out"]]
    assert statuses == [201, 201, 201, 201, 503, 200, 201, 400]
    assert "full" in full["out"][4]["body"]
    assert json.loads(full["out"][5]["body"]) == {"deleted": 2}
    assert sorted({k.split("/")[1] for k in full["keys"] if k.startswith("requests/")}) == [
        "CCCCCCCCCCC", "DDDDDDDDDDD", "FFFFFFFFFFF"]
    assert "catalog.json" in full["keys"]
    off = worker(objects={"catalog.json": json.dumps(CATALOG | {"requests": {"on": False}})},
                 requests=[ask("https://youtu.be/BBBBBBBBBBB")])
    assert off["out"][0]["status"] == 403 and off["fetched"] == []
    empty = worker(requests=[ask("https://youtu.be/BBBBBBBBBBB")])
    assert empty["out"][0]["status"] == 503


def test_the_web_page_sends_a_request_and_says_what_happened(library):
    files = website(library)
    got = node("answer", STATIC / "web.js", files=files, posted=[201, {"title": "Gole Sangam"}],
               calls=[["/api/requests"],
                      ["/api/requests", {"json": {"url": "https://youtu.be/BBBBBBBBBBB",
                                                  "name": "Sara", "note": ""}}]])
    assert got["out"][0]["ok"] == {"on": True, "max": 100, "text_max": 200, "check_seconds": 5.0}
    assert got["out"][1]["ok"] == {"title": "Gole Sangam"}
    assert got["sent"] == [{"path": "/requests", "type": "application/json", "body": {
        "url": "https://youtu.be/BBBBBBBBBBB", "name": "Sara", "note": ""}}]
    refused = node("answer", STATIC / "web.js", files=files,
                   posted=[503, {"error": "The list of song requests is full right now."}],
                   calls=[["/api/requests", {"json": {"url": "x"}}]])
    assert refused["out"] == [{"error": "The list of song requests is full right now.",
                               "status": 503}]
    offline = node("answer", STATIC / "web.js", files=files, postOffline=True,
                   calls=[["/api/requests", {"json": {"url": "x"}}]])
    assert offline["out"][0]["error"] == "Can't send the request. Check the internet connection."


class RequestsSite:
    """The song requests on the website (web.Website.requests and drop_requests)."""

    def __init__(self, requests, fail_drop=False):
        self.waiting, self.dropped, self.fail_drop = list(requests), [], fail_drop

    def requests(self):
        return list(self.waiting)

    def drop_requests(self, videos):
        if self.fail_drop:
            raise web.WebError("Can't reach karaoke.example.com.")
        self.dropped += videos
        self.waiting = [r for r in self.waiting if r["video"] not in videos]


def asked_for(video, at, **more):
    return {"video": video, "url": web.WATCH + video, "title": None, "channel": None,
            "name": "", "note": "", "at": at} | more


def test_the_songs_page_lists_requests_adds_and_dismisses_them(library, monkeypatch):
    library.db.update_song("rose", source_url=web.WATCH + "AAAAAAAAAAA")
    site = RequestsSite([
        asked_for("BBBBBBBBBBB", "2026-12-01T10:00:00Z", title="Gole Sangam", name="Sara",
                  note="please!"),
        asked_for("AAAAAAAAAAA", "2026-12-02T10:00:00Z", title="Red Rose"),
        asked_for("BBBBBBBBBBB", "2026-12-03T10:00:00Z", title="Gole Sangam"),
        asked_for("CCCCCCCCCCC", "2026-12-02T12:00:00Z", unchecked="YouTube did not answer"),
        {"video": "DDDDDDDDDDD", "unreadable": True},
        {"video": "../x"},
    ])
    monkeypatch.setattr(web, "Website", lambda *a: site)
    links = []

    def add_url(url):
        links.append(url)
        return {"songs": [{"id": "new1", "title": "Gole Sangam"}], "failed": [],
                "playlist": None, "warnings": []}

    monkeypatch.setattr(library, "add_url", add_url)
    with TestClient(create_app(library, start_pipeline=False)) as c:
        assert c.get("/api/web/requests").json() == {"url": "", "requests": []}  # not set up
        assert c.delete("/api/web/requests/BBBBBBBBBBB").status_code == 503
        library.settings.update({"web_url": "https://karaoke.example.com"})
        got = c.get("/api/web/requests").json()["requests"]
        assert [r["video"] for r in got] == ["BBBBBBBBBBB", "CCCCCCCCCCC", "AAAAAAAAAAA",
                                             "DDDDDDDDDDD"]
        gole, unchecked, rose, unreadable = got
        assert [a["name"] for a in gole["asked"]] == ["", "Sara"]  # the latest first
        assert gole["title"] == "Gole Sangam" and gole["song"] is None
        assert rose["song"] == {"id": "rose", "title": "A Red, Red Rose", "status": "ready"}
        assert unchecked["notices"] == ["Not checked when asked for: YouTube did not answer."]
        assert unreadable["asked"] == [] and "could not be read" in unreadable["notices"][0]
        assert c.post("/api/web/requests/nope/add").status_code == 400
        added = c.post("/api/web/requests/BBBBBBBBBBB/add").json()
        assert links == [web.WATCH + "BBBBBBBBBBB"] and added["notices"] == []
        assert site.dropped == ["BBBBBBBBBBB"]
        assert c.delete("/api/web/requests/AAAAAAAAAAA").json() == {"dismissed": "AAAAAAAAAAA"}
        assert [r["video"] for r in c.get("/api/web/requests").json()["requests"]] == [
            "CCCCCCCCCCC", "DDDDDDDDDDD"]
        site.fail_drop = True
        added = c.post("/api/web/requests/CCCCCCCCCCC/add").json()
        assert "still listed" in added["notices"][0]  # added all the same
        res = c.delete("/api/web/requests/CCCCCCCCCCC")
        assert res.status_code == 502 and "not dismissed" in res.json()["error"]

        def unreachable():
            raise web.WebError("Can't reach karaoke.example.com.")

        site.requests = unreachable
        res = c.get("/api/web/requests")
        assert res.status_code == 502 and "Can't check the song requests" in res.json()["error"]


def test_the_web_player_gets_smaller_copies_of_the_music_made_once(library):
    from karaoke import media

    library.settings.update({"web_music_kbps": 64, "web_voice_kbps": 32})
    files, catalog, _ = published(library)
    d = library.song_dir("rose")
    music, voice = files["media/rose/instrumental.mp3"], files["media/rose/vocals.mp3"]
    assert (music.path, voice.path) == (d / "web-instrumental-64.mp3", d / "web-vocals-32m.mp3")
    assert media.decode(voice.path, 44100, 2).shape[0] > 0  # a real MP3
    probe = subprocess.run([media.ffmpeg_exe(), "-hide_banner", "-i", str(voice.path)],
                           capture_output=True, text=True).stderr
    assert "mono" in probe and "32 kb/s" in probe
    assert (d / "instrumental.mp3").exists()  # this computer's own are kept as they are
    rose = next(s for s in catalog["songs"] if s["id"] == "rose")
    assert rose["md5"]["vocals.mp3"] == voice.md5  # what the Android app checks
    made = voice.path.stat().st_mtime_ns
    published(library)
    assert voice.path.stat().st_mtime_ns == made  # not made again
    os.utime(d / "vocals.mp3")  # processed again: newer music
    time.sleep(0.01)
    os.utime(d / "vocals.mp3")
    published(library)
    assert voice.path.stat().st_mtime_ns != made
    mark = web.library_mark(library)
    library.settings.update({"web_voice_kbps": 0})  # the same files as here
    assert web.library_mark(library) != mark  # published again by itself
    files, _, _ = published(library)
    assert files["media/rose/vocals.mp3"].path == d / "vocals.mp3"
    assert not list(d.glob("web-vocals-*"))  # ... and the copies are not kept


# ---------- plays on the web player and in Android Auto ----------
def played(song, device, **more):
    return {"path": "/played", "method": "POST", "headers": {"Content-Type": "application/json"},
            "body": json.dumps({"id": song, "device": device, **more})}


def test_the_website_keeps_each_play_until_the_computer_counts_it():
    import time as clock

    now = clock.time() * 1000
    got = worker(key="sekret", objects={"songs/rose.json": "{}", "catalog.json": "{}"}, requests=[
        played("rose", "web"),
        played("rose", "car", at=now - 3600_000),  # kept in the car while it was offline
        played("rose", "car", at=now + 3600_000),  # in the future: now instead
        played("gone12", "web"), played("rose", "tv"), played("../x", "web"),
        {"path": "/played"},
        {"path": "/_publish", "headers": AUTH},
        {"path": "/_publish/plays"},
        {"path": "/_publish/plays", "headers": AUTH},
        {"path": "/_publish/plays/delete", "method": "POST", "headers": AUTH,
         "body": json.dumps({"keys": ["catalog.json"]})},
    ])
    out = got["out"]
    assert [r["status"] for r in out] == [201, 201, 201, 404, 400, 400, 405, 200, 401, 200, 400]
    assert not any(k.startswith("plays/") for k in json.loads(out[7]["body"])["files"])
    plays = sorted(json.loads(out[9]["body"])["plays"], key=lambda p: (p["device"], p["at"]))
    assert [(p["id"], p["device"]) for p in plays] == [("rose", "car"), ("rose", "car"),
                                                       ("rose", "web")]
    assert abs(plays[0]["at"] - (now / 1000 - 3600)) < 1
    assert all(abs(p["at"] - now / 1000) < 60 for p in plays[1:])
    assert "catalog.json" in got["keys"]
    taken = worker(key="sekret", objects={"songs/rose.json": "{}"}, requests=[
        played("rose", "web"), {"path": "/_publish/plays", "headers": AUTH}])
    key = json.loads(taken["out"][1]["body"])["plays"][0]["key"]
    gone = worker(key="sekret", objects={key: ""}, requests=[
        {"path": "/_publish/plays/delete", "method": "POST", "headers": AUTH,
         "body": json.dumps({"keys": [key]})}])
    assert json.loads(gone["out"][0]["body"]) == {"deleted": 1} and gone["keys"] == []


class PlaysSite(FakeWebsite):
    def __init__(self, plays, files=None):
        super().__init__(files)
        self.waiting = plays

    def plays(self):
        return list(self.waiting)

    def drop_plays(self, keys):
        self.calls.append(("drop_plays", sorted(keys)))
        self.waiting = [p for p in self.waiting if p["key"] not in keys]


def test_the_computer_counts_the_websites_plays_and_takes_them_off(library):
    site = PlaysSite([
        {"key": "plays/1-a-web-rose", "id": "rose", "device": "web", "at": 1000.0},
        {"key": "plays/2-b-car-rose", "id": "rose", "device": "car", "at": 2000.0},
        {"key": "plays/3-c-car-ocean", "id": "ocean", "device": "car", "at": 1500.0},
        {"key": "plays/4-d-web-deleted", "id": "deleted", "device": "web", "at": 1600.0},
    ], files={"plays/1-a-web-rose": None, "requests/x/1.json": None})
    assert web.count_plays(library, site) == 3
    assert library.db.plays()["rose"] == (2, 2000.0)
    assert library.db.plays()["ocean"] == (1, 1500.0)
    assert site.waiting == [] and web.count_plays(library, site) == 0
    # Publishing leaves what visitors left there for this computer.
    web.publish(library, site)
    assert {"plays/1-a-web-rose", "requests/x/1.json"} <= site.there.keys()


def test_the_web_page_counts_a_play_on_the_website(library):
    files = {"/catalog.json": json.loads(web.songs_files(library)[1].data)}
    got = node("answer", STATIC / "web.js", files=files, posted=[201, {"counted": True}],
               calls=[["/api/songs/rose/played", {"json": {"device": "web"}}]])
    assert got["out"] == [{"ok": {}}]
    assert got["sent"] == [{"path": "/played", "type": "application/json",
                            "body": {"id": "rose", "device": "web"}}]


def test_catalog_includes_audio_mood_profiles(library):
    from karaoke import visuals

    _, catalog, _ = published(library)
    for song in catalog["songs"]:
        m = song["mood"]
        assert set(m) == {"e", "b", "p", "h", "v", "t", "r"}
        assert 65 <= m["t"] <= 165
        assert all(0 <= m[k] <= 100 for k in ("e", "b", "p", "h", "v", "r"))
    assert visuals.mood(b"bad") is None


def test_web_voice_note_requires_consent_and_only_the_studio_can_read_it():
    import base64
    import io
    import wave

    payload = io.BytesIO()
    with wave.open(payload, "wb") as a:
        a.setparams((1, 2, 24000, 0, "NONE", ""))
        a.writeframes(b"\x01\x02" * 240)
    data = payload.getvalue()
    request = {"path": "/voice-note", "binary": base64.b64encode(data).decode(), "method": "POST"}
    headers = {"Content-Length": str(len(data)), "Content-Type": "audio/wav"}
    key = "voice/ab12"
    private = {"Authorization": "Bearer test-key"}
    got = worker(key="test-key", objects={key: "private", "catalog.json": json.dumps({
        "radio": {"contact": {"seconds": 20, "capacity": 2}}})}, requests=[
        {"path": "/voice-note"}, {**request, "headers": headers},
        {**request, "headers": {**headers, "X-Voice-Consent": "broadcast"}},
        {"path": "/" + key}, {"path": "/_publish/voice"},
        {"path": "/_publish", "headers": private}, {"path": "/_publish/voice", "headers": private},
        {"path": "/_publish/" + key, "headers": private},
        {"path": "/_publish/voice/delete", "headers": private, "method": "POST",
         "body": json.dumps({"key": key})}])
    responses = got["out"]
    assert [x["status"] for x in responses] == [200, 400, 201, 404, 401, 200, 200, 200, 200]
    assert key not in responses[5]["body"] and key not in got["keys"]
    assert len(json.loads(responses[6]["body"])["keys"]) == 2
    assert base64.b64decode(json.loads(responses[7]["body"])["audio"]) == b"private"


def test_producer_notes_have_distinct_private_keys_and_share_the_limit():
    import base64
    import io
    import wave

    payload = io.BytesIO()
    with wave.open(payload, "wb") as audio:
        audio.setparams((1, 2, 24000, 0, "NONE", ""))
        audio.writeframes(b"\x01\x02" * 240)
    raw = payload.getvalue()

    def send(choice):
        return {"path": "/voice-note", "binary": base64.b64encode(raw).decode(), "method": "POST",
                "headers": {"Content-Length": str(len(raw)), "Content-Type": "audio/wav",
                            "X-Voice-Consent": choice}}

    private = {"Authorization": "Bearer test-key"}
    catalog = json.dumps({"radio": {"contact": {"seconds": 20, "capacity": 1}}})
    got = worker(key="test-key", objects={"catalog.json": catalog}, requests=[
        send("unknown"), send("producer"), send("broadcast"),
        {"path": "/_publish/voice", "headers": private},
        {"path": "/_publish", "headers": private}])
    responses = got["out"]
    assert [x["status"] for x in responses] == [400, 201, 503, 200, 200]
    (key,) = json.loads(responses[3]["body"])["keys"]
    assert re.fullmatch(r"voice/producer-[a-f0-9-]+", key)
    assert key not in responses[4]["body"]
    result = worker(key="test-key", objects={key: "private"}, requests=[
        {"path": "/" + key}, {"path": "/_publish/" + key, "headers": private},
        {"path": "/_publish/voice/delete", "headers": private, "method": "POST",
         "body": json.dumps({"key": key})}])
    assert [x["status"] for x in result["out"]] == [404, 200, 200]
    assert key not in result["keys"]
