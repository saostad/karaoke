"""Adding songs by YouTube link. yt-dlp is replaced by a fake that behaves like the real
module's lookup/download (same return types, same LinkError on bad links)."""

import re
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from karaoke import download
from karaoke.download import Downloaded, LinkError, LinkInfo, Lookup, find_url, vtt_to_lrc
from karaoke.service import ServiceError

VIDEO = "https://www.youtube.com/watch?v=3KxV52Ih0YM"


class FakeDownloader:
    LinkError = LinkError

    def __init__(self, media: Path, subtitles: dict[str, str] | None = None):
        self.media, self.subtitles = media, subtitles or {}
        self.lookups: list[str] = []
        self.downloads: list[str] = []

    def lookup(self, url, settings):
        self.lookups.append(url)
        link = find_url(url)
        if not link:  # same check and message style as the real lookup
            raise LinkError("That is not a link. Paste a YouTube address starting with https://")
        if "list=" in link:
            return Lookup(items=[LinkInfo(f"{VIDEO}{i}", f"Song {i}", "Mahasti", 200.0)
                                 for i in range(2)],
                          rejected=[{"url": "x", "error": "Mix: 90 min is longer than the "
                                     "15 min limit"}], playlist_title="Best of")
        return Lookup(items=[LinkInfo(VIDEO, "Bia Benevisim", "Mahasti", 315.0)])

    def download(self, url, dest_dir, settings):
        self.downloads.append(url)
        dest_dir.mkdir(parents=True, exist_ok=True)
        media = dest_dir / "3KxV52Ih0YM.mp3"
        shutil.copy(self.media, media)
        subs = {code: download.subtitles_file(media, code) for code in self.subtitles}
        for code, path in subs.items():
            path.write_text(self.subtitles[code], "utf-8")
        return Downloaded(media=media, info=LinkInfo(url, "Bia Benevisim", "Mahasti", 2.0),
                          subtitles=subs,
                          warnings=["Some formats may be missing"])


@pytest.fixture
def fake(service, tone_mp3):
    f = FakeDownloader(tone_mp3)
    service.downloader = f
    return f


def test_add_url_lists_song_before_download_and_dedupes(service, fake):
    res = service.add_url(f"Watch this! {VIDEO}")  # phone share text with the link inside
    (song,) = res["songs"]
    assert (song["title"], song["artist"], song["source_url"]) == \
        ("Bia Benevisim", "Mahasti", VIDEO)
    assert service.pipeline.calls == [(song["id"], "download")]
    steps = {s["name"]: s["status"] for s in service.get_song(song["id"])["steps"]}
    assert steps["download"] == "pending"
    again = service.add_url(VIDEO)["songs"][0]
    assert again["id"] == song["id"] and again["already_added"]
    assert len(service.list_songs()) == 1


def test_adding_a_failed_song_again_retries_it(service, fake):
    song = service.add_url(VIDEO)["songs"][0]
    service.db.update_song(song["id"], status="error", error="Download failed")
    again = service.add_url(VIDEO)["songs"][0]
    assert again["id"] == song["id"] and again["retried"]
    assert service.pipeline.calls == [(song["id"], "download")] * 2
    service.db.update_song(song["id"], status="ready", error=None)
    assert not service.add_url(VIDEO)["songs"][0]["retried"]  # never redo a finished song
    assert len(service.pipeline.calls) == 2


def test_song_list_has_the_progress_of_unfinished_songs(service, fake):
    """The TV and the guests' page read progress from the list."""
    song = service.add_url(VIDEO)["songs"][0]
    service.db.set_step(song["id"], "download", "running")
    (listed,) = service.list_songs()
    assert {s["name"]: s["status"] for s in listed["steps"]}["download"] == "running"
    service.db.update_song(song["id"], status="ready")
    assert "steps" not in service.list_songs()[0]


def test_add_url_rejects_non_links_with_400(service, fake):
    with pytest.raises(ServiceError) as exc:
        service.add_url("bia benevisim")
    assert exc.value.status == 400 and "not a link" in str(exc.value)


def test_playlist_adds_each_video_and_reports_rejected(service, fake):
    res = service.add_url("https://www.youtube.com/playlist?list=PL1")
    assert [s["title"] for s in res["songs"]] == ["Song 0", "Song 1"]
    assert res["playlist"] == "Best of"
    assert "longer than" in res["failed"][0]["error"]


def test_file_songs_skip_the_download_step(service, tone_mp3):
    song = service.add_file(tone_mp3, enqueue=False)
    steps = {s["name"]: s["status"] for s in service.get_song(song["id"])["steps"]}
    assert steps["download"] == "skipped"
    with pytest.raises(ServiceError, match="not a link"):
        service.process(song["id"], "download")


def test_reprocessing_a_link_song_without_its_file_downloads_again(service, fake):
    song = service.add_url(VIDEO, enqueue=False)["songs"][0]
    service.process(song["id"], "separate")
    assert service.pipeline.calls[-1] == (song["id"], "download")


def test_download_step_stores_file_subtitles_and_notices(service, tone_mp3, monkeypatch):
    from karaoke import language
    from karaoke.language import Detected
    from karaoke.pipeline import Pipeline

    monkeypatch.setattr(language, "detect", lambda *_a: Detected("fa", 0.9, "fa", "Persian", 0.9,
                                                                 True, "m"))
    service.downloader = FakeDownloader(tone_mp3, {"en": "[00:01.00]Come, let's write\n",
                                                   "fa": "[00:01.00]بیا بنویسیم\n"})
    song = service.add_url(VIDEO, enqueue=False)["songs"][0]
    pipe = Pipeline(service)
    ctx = {"song": service.db.song(song["id"]), "dir": service.song_dir(song["id"]),
           "vocals16k": None}
    detail = pipe._step_download(ctx)
    stored = service.db.song(song["id"])
    assert Path(stored["source_path"]).is_file()
    assert stored["source_path"].startswith(str(service.downloads_dir))
    assert stored["duration"] == pytest.approx(2.0, abs=0.1)
    assert detail["subtitles"] == ["en", "fa"]
    assert ctx["song"]["source_path"] == stored["source_path"]  # next step reads the file
    assert any("Some formats may be missing" in n for n in stored["notices"])
    # the subtitles in the sung language are used instead of transcribing (the others are a
    # translation), labelled by where they came from
    out = pipe._step_transcribe(ctx)
    assert out["_status"] == "skipped"
    lyrics = service.get_song(song["id"])["lyrics"]
    assert lyrics["note"] == "from the video's subtitles"
    assert lyrics["data"]["lines"][0]["words"][0]["text"] == "بیا"
    service.delete_song(song["id"])  # downloaded files are owned by the app
    assert not Path(stored["source_path"]).exists()
    assert not list(service.downloads_dir.glob("*.lrc"))


def test_download_keeps_the_subtitles_of_every_language(tmp_path, monkeypatch, data_dir):
    import yt_dlp

    from karaoke.config import Settings

    class YoutubeDL:  # writes the files yt-dlp would, named as it names them
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def extract_info(self, url, download):
            media = tmp_path / "abc.mp4"
            media.write_bytes(b"")
            subs = {}
            for lang in ("en-US", "en", "fa"):
                wanted = any(re.fullmatch(x, lang) for x in self.opts["subtitleslangs"])
                assert wanted, f"{lang} is not asked for"
                path = tmp_path / f"abc.{lang}.vtt"
                path.write_text(f"WEBVTT\n\n00:01.000 --> 00:02.000\n{lang} words\n", "utf-8")
                subs[lang] = {"ext": "vtt", "filepath": str(path)}
            return {"id": "abc", "title": "T", "webpage_url": url, "duration": 2,
                    "requested_downloads": [{"filepath": str(media)}],
                    "requested_subtitles": subs}

    monkeypatch.setattr(yt_dlp, "YoutubeDL", YoutubeDL)
    old = tmp_path / "abc.fa.lrc"
    old.write_text("[00:01.00]old\n", "utf-8")
    got = download.download(VIDEO, tmp_path, Settings())
    assert {k: p.name for k, p in got.subtitles.items()} == {"en": "abc.en.lrc",
                                                             "fa": "abc.fa.lrc"}
    assert got.subtitles["en"].read_text("utf-8") == "[00:01.00]en-US words\n"
    assert old.read_text("utf-8") == "[00:01.00]fa words\n"
    assert not list(tmp_path.glob("*.vtt"))


def test_vtt_to_lrc_drops_tags_labels_and_repeats():
    vtt = ("WEBVTT\n\n00:00:05.000 --> 00:00:07.000\n[موسیقی]\n\n"
           "00:00:12.340 --> 00:00:15.000\n<c>بیا</c> بنویسیم\n\n"
           "00:00:15.000 --> 00:00:16.000\nبیا بنویسیم\n\n"
           "01:02:03.500 --> 01:02:05.000\n♪ روی ماسه‌ها ♪\n")
    assert vtt_to_lrc(vtt) == "[00:12.34]بیا بنویسیم\n[62:03.50]روی ماسه‌ها\n"


def test_clean_strips_yt_dlp_prefixes():
    assert download._clean("ERROR: [youtube] 3KxV52Ih0YM: Video unavailable") == \
        "Video unavailable"
    assert download._clean("[youtube:tab] YouTube said: INFO - 3 unavailable videos are "
                           "hidden") == "YouTube said: INFO - 3 unavailable videos are hidden"


def test_find_url_in_share_text():
    assert find_url("Bia Benevisim https://youtu.be/3KxV52Ih0YM.") == \
        "https://youtu.be/3KxV52Ih0YM"
    assert find_url("no link here") is None


def test_link_info_splits_artist_from_title():
    info = download._link_info({"title": "Mahasti - Bia Benevisim / مهستی ـ بیا بنویسیم",
                                "channel": "TaranehEnterprise", "webpage_url": VIDEO,
                                "duration": 315})
    assert (info.artist, info.title) == ("Mahasti", "Bia Benevisim / مهستی ـ بیا بنویسیم")
    topic = download._link_info({"title": "Bia Benevisim", "track": "Bia Benevisim",
                                 "channel": "Mahasti - Topic", "webpage_url": VIDEO})
    assert (topic.artist, topic.title) == ("Mahasti", "Bia Benevisim")


def test_api_url_and_share_target(service, fake):
    from karaoke.server import create_app

    client = TestClient(create_app(service, start_pipeline=False))
    r = client.post("/api/songs/url", json={"url": VIDEO})
    assert r.status_code == 200 and r.json()["songs"][0]["source_url"] == VIDEO
    assert client.post("/api/songs/url", json={}).status_code == 400
    bad = client.post("/api/songs/url", json={"url": "hello"})
    assert bad.status_code == 400 and "not a link" in bad.json()["error"]
    share = client.get("/share", params={"text": f"Bia Benevisim {VIDEO}"},
                       follow_redirects=False)
    assert share.status_code == 303
    assert share.headers["location"] == \
        "/#/add?url=https%3A%2F%2Fwww.youtube.com%2Fwatch%3Fv%3D3KxV52Ih0YM"
    manifest = client.get("/manifest.webmanifest")
    assert manifest.status_code == 200 and manifest.json()["share_target"]["action"] == "/share"


def test_existing_library_gets_download_step_on_upgrade(data_dir):
    import sqlite3

    from karaoke.db import DB

    data_dir.mkdir(parents=True)
    old = sqlite3.connect(data_dir / "old.db")
    old.executescript(
        "CREATE TABLE songs (id TEXT PRIMARY KEY, title TEXT NOT NULL, artist TEXT,"
        " source_path TEXT NOT NULL UNIQUE, lyrics_path TEXT, has_video INTEGER NOT NULL"
        " DEFAULT 0, duration REAL NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'queued',"
        " error TEXT, offset_ms INTEGER NOT NULL DEFAULT 0, lyrics_version INTEGER NOT NULL"
        " DEFAULT 0, notices TEXT NOT NULL DEFAULT '[]', created_at REAL NOT NULL,"
        " updated_at REAL NOT NULL);"
        "CREATE TABLE steps (song_id TEXT NOT NULL, name TEXT NOT NULL, status TEXT NOT NULL,"
        " started_at REAL, finished_at REAL, error TEXT, detail TEXT NOT NULL DEFAULT '{}',"
        " PRIMARY KEY (song_id, name));"
        "INSERT INTO songs (id, title, source_path, created_at, updated_at)"
        " VALUES ('a', 'Old', '/x.mp3', 0, 0);")
    old.commit()
    old.close()
    db = DB(data_dir / "old.db")
    assert db.song("a")["source_url"] is None
    steps = {s["name"]: s["status"] for s in db.steps("a")}
    assert steps["download"] == steps["correct"] == "skipped"
