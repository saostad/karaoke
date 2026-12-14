import asyncio
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from karaoke import media
from karaoke.config import Settings, SettingsValidationError
from karaoke.service import ServiceError


def test_settings_validate_and_persist(data_dir):
    s = Settings()
    with pytest.raises(SettingsValidationError) as exc:
        s.update({"asr_beam_size": 99, "device": "gpu", "nope": 1})
    assert set(exc.value.errors) == {"asr_beam_size", "device", "nope"}
    assert s["asr_beam_size"] == 1  # nothing applied when anything is invalid
    s.update({"asr_beam_size": 3})
    assert Settings()["asr_beam_size"] == 3


def test_singer_steps_are_percentages_from_low_to_high(data_dir):
    s = Settings()
    assert s.update({"singer_steps": " 30%, 0,5 , 5,"})["singer_steps"] == "0, 5, 30"
    for wrong in ("", "10", "0, 101", "-1, 5", "0, loud"):
        with pytest.raises(SettingsValidationError, match="numbers from 0 to 100"):
            s.update({"singer_steps": wrong})
    assert s["singer_steps"] == "0, 5, 30"


def test_corrupt_settings_file_falls_back_visibly(data_dir):
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "settings.json").write_text("{not json")
    s = Settings()
    assert s["language"] == "auto"
    assert s.load_warnings  # surfaced on the Settings page


def test_add_file_parses_title_and_enqueues(service, tone_mp3):
    song = service.add_file(tone_mp3)
    assert (song["title"], song["artist"]) == ("Song Title", "Artist")
    assert song["duration"] == pytest.approx(2.0, abs=0.1)
    assert service.pipeline.calls == [(song["id"], "extract")]
    assert service.add_file(tone_mp3)["id"] == song["id"]  # same file is not added twice


def test_add_file_picks_up_sidecar_lyrics(service, tone_mp3):
    tone_mp3.with_suffix(".txt").write_text("سلام دنیا\n", "utf-8")
    song = service.add_file(tone_mp3, enqueue=False)
    assert song["lyrics_path"].endswith(".txt")
    assert service.pipeline.calls == []


def test_rejects_non_media(service, tmp_path):
    bad = tmp_path / "notes.pdf"
    bad.write_text("x")
    with pytest.raises(ServiceError, match="Unsupported"):
        service.add_file(bad)


def test_save_lyrics_version_conflict_and_realign(service, tone_mp3):
    song = service.add_file(tone_mp3, enqueue=False)
    r = service.save_lyrics(song["id"], {"text": "یک دو\nسه"}, source="agent", model="m",
                            expected_version=0)
    assert r == {"version": 1, "timed": False, "realign": True}
    assert service.pipeline.calls == [(song["id"], "align")]
    with pytest.raises(ServiceError) as exc:  # a stale editor must not overwrite
        service.save_lyrics(song["id"], {"text": "x"}, source="human", expected_version=0)
    assert exc.value.status == 409
    stored = service.get_song(song["id"])["lyrics"]
    assert (stored["source"], stored["model"]) == ("agent", "m")


def test_api_roundtrip(service, tone_mp3):
    from karaoke.server import create_app

    fake = service.pipeline
    app = create_app(service, start_pipeline=False)
    service.attach_pipeline(fake)  # create_app attached a real (unstarted) pipeline
    client = TestClient(app)
    with tone_mp3.open("rb") as fh:
        r = client.post("/api/upload", files={"files": (tone_mp3.name, fh, "audio/mpeg")})
    assert r.status_code == 200, r.text
    sid = r.json()["songs"][0]["id"]

    r = client.put(f"/api/songs/{sid}/lyrics", json={
        "lines": [{"words": [{"text": "سلام", "start": 1.0, "end": 1.5}]}], "source": "human"})
    assert r.json()["timed"] is True
    lrc = client.get(f"/api/songs/{sid}/lyrics.lrc").text
    assert "[00:01.00]سلام" in lrc

    assert client.put(f"/api/songs/{sid}/offset", json={"offset_ms": 99999}).status_code == 400
    assert client.get("/api/songs/missing").status_code == 404
    r = client.put("/api/settings", json={"asr_beam_size": 0})
    assert r.status_code == 400 and "asr_beam_size" in r.json()["fields"]
    r = client.put(f"/api/songs/{sid}/lyrics", content=b"nope",
                   headers={"content-type": "application/json"})
    assert r.status_code == 400
    languages = client.get("/api/agent/playbook").json()["languages"]
    assert languages["en"] == {"name": "English", "transcription_prompt": "The lyrics of a song."}
    assert client.get("/").status_code == 200


def test_title_from_youtube_topic_filename():
    from karaoke.service import _title_from

    assert _title_from(Path("Mahasti_Topic_Bia_Benevisim.mp3"), None, None) == \
        ("Bia Benevisim", "Mahasti")
    assert _title_from(Path("Googoosh - Pol [dQw4w9WgXcQ].mp4"), None, None) == \
        ("Pol", "Googoosh")


def test_transcription_model_is_a_dropdown_of_tested_persian_models(data_dir):
    import pytest

    from karaoke.config import Settings, SettingsError

    st = Settings()
    field = next(f for f in Settings.schema() if f["key"] == "asr_model_hf")
    assert field["kind"] == "choice"
    assert field["default"] == "givia/whisper-large-v3-turbo-persian"
    assert {"BuzzASR/persian", "MohammadGholizadeh/whisper-large-v3-turbo-persian",
            "openai/whisper-large-v3"} <= set(field["choices"])
    st.update({"asr_model_hf": "BuzzASR/persian"})
    assert Settings()["asr_model_hf"] == "BuzzASR/persian"  # saved and reloaded
    with pytest.raises(SettingsError):
        st.update({"asr_model_hf": "some/untested-model"})


def test_countdown_can_be_turned_off_and_tuned(data_dir):
    from karaoke.config import Settings, SettingsError

    st = Settings()
    assert (st["countdown_enabled"], st["countdown_min_gap"], st["countdown_seconds"]) == (
        True, 6.0, 3)
    st.update({"countdown_enabled": False, "countdown_min_gap": 10, "countdown_seconds": 5})
    again = Settings()  # saved and reloaded
    assert (again["countdown_enabled"], again["countdown_min_gap"],
            again["countdown_seconds"]) == (False, 10.0, 5)
    with pytest.raises(SettingsError):
        st.update({"countdown_seconds": 0})
    with pytest.raises(SettingsError):
        st.update({"countdown_min_gap": 1})


def test_artwork_comes_from_the_video_and_is_cached(service, tmp_path):
    import subprocess

    import pytest

    from karaoke.service import ServiceError

    video = tmp_path / "Singer - Clip.mp4"
    subprocess.run([media.ffmpeg_exe(), "-v", "error", "-y", "-f", "lavfi",
                    "-i", "testsrc=size=320x180:rate=10", "-f", "lavfi",
                    "-i", "sine=frequency=440", "-t", "2", "-shortest",
                    "-pix_fmt", "yuv420p", str(video)], check=True)
    song = service.add_file(video, enqueue=False)
    thumb = service.thumbnail(song["id"])
    assert thumb.read_bytes()[:2] == b"\xff\xd8"  # a JPEG
    mtime = thumb.stat().st_mtime_ns
    assert service.thumbnail(song["id"]).stat().st_mtime_ns == mtime  # cached, not remade

    with pytest.raises(ServiceError) as exc:
        service.thumbnail("nope")
    assert exc.value.status == 404


def test_artwork_is_revalidated_so_a_remade_picture_shows(service, tmp_path):
    import subprocess

    from karaoke.server import create_app

    video = tmp_path / "Singer - Clip.mp4"
    subprocess.run([media.ffmpeg_exe(), "-v", "error", "-y", "-f", "lavfi",
                    "-i", "testsrc=size=320x180:rate=10", "-f", "lavfi",
                    "-i", "sine=frequency=440", "-t", "1", "-shortest",
                    "-pix_fmt", "yuv420p", str(video)], check=True)
    song = service.add_file(video, enqueue=False)
    fake = service.pipeline
    client = TestClient(create_app(service, start_pipeline=False))
    service.attach_pipeline(fake)
    url = f"/media/{song['id']}/thumb.jpg"
    r = client.get(url)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"
    etag = r.headers["etag"]
    assert client.get(url, headers={"If-None-Match": etag}).status_code == 304

    thumb = service.song_dir(song["id"]) / "thumb.jpg"
    thumb.write_bytes(thumb.read_bytes() + b"\0")  # remade picture: different size/time
    assert client.get(url, headers={"If-None-Match": etag}).status_code == 200


def test_artwork_asked_for_by_two_screens_is_made_once(service, tone_mp3, monkeypatch):
    song = service.add_file(tone_mp3, enqueue=False)
    made, results = [], []
    other = threading.Thread(target=lambda: results.append(service.thumbnail(song["id"])))

    def draw(src, out, at_seconds, width):
        made.append(out)
        if len(made) == 1:  # the second screen asks while the first picture is being made
            other.start()
            other.join(0.1)
        out.write_bytes(b"jpeg")

    monkeypatch.setattr(media, "has_picture", lambda src: True)
    monkeypatch.setattr(media, "thumbnail", draw)
    first = service.thumbnail(song["id"])
    other.join(5)
    assert results == [first] and len(made) == 1


def test_artwork_cuts_off_letterbox_bars(tmp_path):
    import subprocess

    # A 16:9 picture boxed into a 4:3 frame: black bars above and below.
    video = tmp_path / "boxed.mp4"
    subprocess.run([media.ffmpeg_exe(), "-v", "error", "-y", "-f", "lavfi",
                    "-i", "testsrc=size=320x180:rate=10", "-t", "2",
                    "-vf", "pad=320:240:0:30:black", "-pix_fmt", "yuv420p", str(video)],
                   check=True)
    out = tmp_path / "thumb.jpg"
    media.thumbnail(video, out, 0.5, 320)
    import re

    _, info, _ = media._inspect(out)
    assert re.search(r"Video: mjpeg.*?, (\d+x\d+)", info)[1] == "320x180"


def test_audio_without_cover_art_has_no_artwork(service, tone_mp3):
    import pytest

    from karaoke.service import ServiceError

    song = service.add_file(tone_mp3, enqueue=False)
    with pytest.raises(ServiceError) as exc:
        service.thumbnail(song["id"])
    assert exc.value.status == 404 and "no artwork" in str(exc.value)


def test_deleting_a_song_whose_files_are_in_use_changes_nothing(service, tone_mp3, monkeypatch):
    song = service.add_file(tone_mp3, enqueue=False)
    folder = service.song_dir(song["id"])
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "vocals.mp3").write_bytes(b"x")
    real_rename = Path.rename

    def in_use(self, target):  # what Windows does while the TV streams vocals.mp3
        if self == folder:
            raise PermissionError(32, "The process cannot access the file")
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", in_use)
    with pytest.raises(ServiceError) as exc:
        service.delete_song(song["id"])
    assert exc.value.status == 409 and "in use" in str(exc.value)
    assert service.get_song(song["id"])["id"] == song["id"]  # still in the library
    assert (folder / "vocals.mp3").exists()


def test_deleting_reports_files_left_behind(service, tone_mp3, monkeypatch):
    import shutil

    song = service.add_file(tone_mp3, enqueue=False)
    folder = service.song_dir(song["id"])
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "thumb.jpg").write_bytes(b"x")
    monkeypatch.setattr(shutil, "rmtree", lambda path, onexc: onexc(None, str(path), None))
    warning = service.delete_song(song["id"])
    assert "could not be deleted" in warning
    with pytest.raises(ServiceError):
        service.get_song(song["id"])  # the song itself is gone


def test_deleting_cleans_up(service, tone_mp3):
    song = service.add_file(tone_mp3, enqueue=False)
    folder = service.song_dir(song["id"])
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "thumb.jpg").write_bytes(b"x")
    assert service.delete_song(song["id"]) is None
    assert not folder.exists() and not folder.with_name(f".deleting-{song['id']}").exists()


def test_remote_counts_only_screens():
    from karaoke.server import Remote

    remote = Remote()
    watching, phone, screen = asyncio.Queue(), asyncio.Queue(), asyncio.Queue()
    remote.subscribers[watching] = ""  # a phone's Remote page
    assert remote.publish({"action": "toggle"}) == 0  # so the phone says no screen is there
    remote.subscribers[phone] = "1"  # a phone with a song open: remote control, not songs
    remote.meta[phone] = {"id": "p", "name": "iPhone", "display": ""}
    assert remote.screens() == []  # so phones show no "On TV" button
    assert remote.publish({"action": "play_song", "id": "x"}) == 0
    remote.subscribers[screen] = "1"  # the Karaoke computer's song list
    remote.meta[screen] = {"id": "c", "name": "Mac Browser", "display": "1"}
    assert remote.screens() == [{"id": "c", "name": "Mac Browser", "kind": "browser"}]
    assert remote.publish({"action": "play_song", "id": "x"}) == 1
    assert (watching.qsize(), phone.qsize(), screen.qsize()) == (1, 0, 1)
    # With the TV open too, the song plays there, and not a second time on the computer.
    tv = asyncio.Queue()
    remote.subscribers[tv] = "tv"
    remote.meta[tv] = {"id": "t", "name": "Karaoke TV", "display": "1"}
    assert [s["kind"] for s in remote.screens()] == ["tv", "browser"]
    assert remote.publish({"action": "play_song", "id": "x"}) == 1
    assert (screen.qsize(), tv.qsize()) == (1, 1)
    assert remote.publish({"action": "toggle"}) == 3  # buttons work for all of them


def test_phones_ask_whether_a_display_is_open(service):
    from karaoke.server import create_app

    client = TestClient(create_app(service, start_pipeline=False))
    assert client.get("/api/remote/screens").json() == {"screens": []}


def test_browsers_check_for_new_pages_after_an_update(service):
    from karaoke.server import create_app

    client = TestClient(create_app(service, start_pipeline=False))
    for path in ("/", "/app.js", "/style.css"):
        got = client.get(path)
        assert got.headers["cache-control"] == "no-cache"
        again = client.get(path, headers={"If-None-Match": got.headers["etag"]})
        assert again.status_code == 304 and again.headers["cache-control"] == "no-cache"


def test_codes_start_with_the_address_the_screen_uses(service, monkeypatch):
    """On two networks, phones near the TV can only be sure of the address the TV uses."""
    from karaoke import server

    monkeypatch.setattr(server, "lan_addresses", lambda: ["10.0.0.2", "192.168.0.5"])
    monkeypatch.setattr(server, "qr_svg", lambda text: f"qr:{text}")
    app = server.create_app(service, start_pipeline=False)
    tv = TestClient(app, base_url="http://192.168.0.5:8765").get("/api/connect").json()
    assert tv["add"] == {"url": "http://192.168.0.5:8765/add", "qr": "qr:http://192.168.0.5:8765/add"}
    assert tv["urls"] == ["http://192.168.0.5:8765/", "http://10.0.0.2:8765/"]
    assert tv["qrs"] == [f"qr:{u}" for u in tv["urls"]]
    here = TestClient(app, base_url="http://localhost:8765").get("/api/connect").json()
    assert here["add"]["url"] == "http://10.0.0.2:8765/add"  # never localhost

    monkeypatch.setattr(server, "lan_addresses", lambda: [])
    none = TestClient(app).get("/api/connect").json()
    assert none["add"] is None and none["urls"] == []


def test_the_address_in_the_code_opens_the_guests_page(service):
    from karaoke.server import create_app

    got = TestClient(create_app(service, start_pipeline=False)).get("/add", follow_redirects=False)
    assert (got.status_code, got.headers["location"]) == (303, "/#/guest")


def test_vpn_addresses_come_after_the_home_networks(monkeypatch):
    from types import SimpleNamespace as NS

    import ifaddr

    from karaoke import server

    class Route:  # the default route goes through the VPN
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

        def connect(self, addr):
            pass

        def getsockname(self):
            return ("100.109.1.2", 50000)

    monkeypatch.setattr(server.socket, "socket", lambda *a: Route())
    found = ["127.0.0.1", "100.109.1.2", "192.168.0.5", ("fe80::1", 0, 0)]
    monkeypatch.setattr(ifaddr, "get_adapters", lambda: [NS(ips=[NS(ip=ip)]) for ip in found])
    assert server.lan_addresses() == ["192.168.0.5", "100.109.1.2"]


def _video_song(service, tmp_path, codec, name):
    import subprocess

    src = tmp_path / name
    subprocess.run([media.ffmpeg_exe(), "-v", "error", "-y", "-f", "lavfi",
                    "-i", "testsrc=size=64x48:rate=10", "-f", "lavfi", "-i", "sine", "-t", "1",
                    "-c:v", codec, "-pix_fmt", "yuv420p", str(src)], check=True)
    song = service.add_file(src, enqueue=False)
    service.db.update_song(song["id"], status="ready")
    return song


def test_players_get_a_video_every_tv_can_play(service, tmp_path):
    """Also for songs that were in the library before: converted when the server starts."""
    from karaoke.pipeline import Pipeline
    from karaoke.server import create_app

    new = _video_song(service, tmp_path, "libvpx-vp9", "new.webm")
    plain = _video_song(service, tmp_path, "libx264", "plain.mp4")
    Pipeline(service).prepare_videos()
    copy = service.song_dir(new["id"]) / "video.mp4"
    assert media.plays_everywhere(copy)
    assert not (service.song_dir(plain["id"]) / "video.mp4").exists()
    client = TestClient(create_app(service, start_pipeline=False))
    assert client.get(f"/media/{new['id']}/video").content == copy.read_bytes()
    assert client.get(f"/media/{plain['id']}/video").content == \
        (tmp_path / "plain.mp4").read_bytes()
    made = copy.stat().st_mtime_ns
    assert service.prepare_video(new["id"]) == "copy" and copy.stat().st_mtime_ns == made
    service.settings.update({"tv_video_copy": False})
    assert service.prepare_video(new["id"]) == "original" and not copy.exists()


def test_a_video_that_cannot_be_converted_is_only_a_warning(service, tmp_path, monkeypatch):
    from karaoke.pipeline import Pipeline

    song = _video_song(service, tmp_path, "libvpx-vp9", "new.webm")

    def fail(*_args):
        raise media.MediaError("ffmpeg could not convert the video")

    monkeypatch.setattr(media, "video_copy", fail)
    Pipeline(service).prepare_videos()
    after = service.db.song(song["id"])
    assert after["status"] == "ready" and "may stutter" in after["notices"][0]
    assert service.video_path(after).name == "new.webm"


def test_every_answer_tells_which_pages_the_server_has(service, tmp_path):
    from karaoke import server

    client = TestClient(server.create_app(service, start_pipeline=False))
    version = client.get("/api/songs").headers["x-karaoke-pages"]
    assert version == client.get("/app.js").headers["x-karaoke-pages"] == server.pages_version()
    (tmp_path / "app.js").write_text("old")
    before = server.pages_version(tmp_path)
    (tmp_path / "app.js").write_text("new")
    assert server.pages_version(tmp_path) != before
