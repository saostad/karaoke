"""Behind the lyrics: the sound levels and the animations made from them (visuals.py and the
page's visuals.js, which must agree), the user's own pictures and videos, and who shows what."""

import io
import json
import os
import shutil
import sqlite3
import subprocess
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from karaoke import export, media, server, visuals
from karaoke.config import Settings
from karaoke.db import DB
from karaoke.lyrics import Line, Lyrics, Word
from karaoke.screens import ScreenOptions
from karaoke.service import ServiceError

VISUALS_JS = Path(__file__).resolve().parent.parent / "karaoke" / "static" / "visuals.js"


def sound(path, *parts):
    """An MP3 of one tone after the other: (Hz, seconds, level)."""
    waves = [level * np.sin(2 * np.pi * hz * np.arange(int(s * 44100)) / 44100)
             for hz, s, level in parts]
    media.encode(np.concatenate(waves).astype(np.float32)[:, None], 44100, path, 192)
    return path


@pytest.fixture(scope="module")
def measured(tmp_path_factory):
    """Music: a low note for 1 s, then silence. Voice: silence, then a higher note for 1 s."""
    d = tmp_path_factory.mktemp("levels")
    return visuals.measure(sound(d / "i.mp3", (80, 1, 0.5), (80, 1, 0)),
                           sound(d / "v.mp3", (80, 1, 0), (1500, 1, 0.5)))


# ---------- the levels ----------------------------------------------------------------

def test_levels_follow_the_music_and_the_voice_as_loud_as_it_is_heard(measured):
    with_singer, without = (visuals.Levels(measured, v) for v in (1.0, 0.0))
    low = with_singer.at(0.5)
    assert low.levels.argmax() < 6 and low.levels.max() > 0.6 and low.beat > 0.2
    assert low.levels[20:].max() < 0.05
    high = with_singer.at(1.6)
    assert 18 <= high.levels.argmax() <= 22 and high.levels.max() > 0.6
    # The singer is off: not heard, not seen.
    assert without.at(1.95).levels[12:].max() < 0.05 < with_singer.at(1.95).levels[12:].max()
    assert visuals.Levels(measured, 0.1).at(1.6).levels.max() < high.levels.max() - 0.3
    assert low.flow < high.flow  # it always moves on
    for t in (-1.0, 0.0, 2.0, 99.0):  # also outside of the song
        assert np.isfinite(with_singer.at(t).levels).all()


def test_a_beat_shows_at_once_and_fades(measured):
    levels = visuals.Levels(measured, 0.0)
    after = [levels.at(t).beat for t in (1.0, 1.2, 1.4, 1.9)]
    assert after == sorted(after, reverse=True) and after[1] > 0.1 and after[-1] < 0.02


def test_the_page_reads_the_same_levels_and_places_the_same_stars(measured, tmp_path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed: cannot run the page's JavaScript")
    (tmp_path / "visuals.mjs").write_bytes(VISUALS_JS.read_bytes())
    (tmp_path / "levels.bin").write_bytes(measured)
    times = [0.0, 0.517, 1.02, 1.6, 1.99, 5.0]
    (tmp_path / "run.mjs").write_text(f"const times = {times};" + """
import { readFileSync } from "node:fs";
import { Levels, STYLES, starTable } from "./visuals.mjs";
const l = new Levels(new Uint8Array(readFileSync("levels.bin")).buffer, 0.3, 1.2);
console.log(JSON.stringify([times.map((t) => l.at(t)), Array.from(starTable()), STYLES]));
""", "utf-8")
    out = subprocess.run([node, "run.mjs"], cwd=tmp_path, capture_output=True, text=True,
                         check=True)
    scenes, stars, styles = json.loads(out.stdout)
    ours = visuals.Levels(measured, 0.3, 1.2)
    for t, page in zip(times, scenes, strict=True):
        mine = ours.at(t)
        assert page["levels"] == pytest.approx(mine.levels.tolist(), abs=1e-5)
        assert page["groups"] == pytest.approx(mine.groups.tolist(), abs=1e-5)
        assert (page["beat"], page["flow"]) == pytest.approx((mine.beat, mine.flow), abs=1e-5)
    assert stars == pytest.approx(visuals.star_table().ravel().tolist(), abs=1e-6)
    assert tuple(styles) == visuals.STYLES


# ---------- the animations ------------------------------------------------------------

@pytest.mark.parametrize("style", visuals.STYLES)
def test_every_animation_moves_lights_up_and_can_be_dimmed(measured, style):
    levels = visuals.Levels(measured, 1.0)
    canvas = visuals.Canvas(192, 108, style, 0.4)
    loud, later = (canvas.draw(levels.at(t)).astype(int) for t in (0.5, 0.9))
    quiet = canvas.draw(visuals.Levels(measured, 0.0).at(1.95)).astype(int)
    assert loud.shape == (108, 192, 3)
    assert loud.mean() > quiet.mean() + 1
    assert (loud != later).any()  # each also drifts by itself
    assert (loud >= np.array(visuals.BACKGROUND)).all()
    dim = visuals.Canvas(192, 108, style, 0.1).draw(levels.at(0.5))
    assert dim.mean() < loud.mean()
    off = visuals.Canvas(192, 108, style, 0.0).draw(levels.at(0.5))
    assert (off == np.array(visuals.BACKGROUND)).all()


def job(tmp_path, **back):
    """2 s of a song with the given background."""
    parts = {"video": None, "loop": False, "picture": None, "blur": False, "style": None,
             "levels": None} | back
    return export.Job(title="t", artist="", duration=2.0, singer=1.0, offset=0.0,
                      instrumental=sound(tmp_path / "i.mp3", (80, 2, 0.1)),
                      vocals=sound(tmp_path / "v.mp3", (80, 2, 0.1)),
                      lyrics=Lyrics([Line([Word("a", 0.9, 1.0)])]), **parts)


OPTS = export.Options(height=180, brightness=0.5, crf=18, audio_kbps=96, still_fps=20,
                      title_seconds=0.0, visual_width=160, visual_strength=1.0,
                      screens=ScreenOptions(0.0, 1.0, 0.0, 0, 6.0))


def frames(video):
    raw = subprocess.run([media.ffmpeg_exe(), "-v", "error", "-i", str(video), "-f", "rawvideo",
                          "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(-1, 180, 320, 3).astype(int)


def test_an_exported_video_has_the_animation_at_the_right_time(tmp_path, measured):
    (tmp_path / "levels.bin").write_bytes(measured)
    export.make_video(job(tmp_path, style="glow", levels=tmp_path / "levels.bin"), OPTS,
                      tmp_path / "out.mp4", lambda done: None)
    got = frames(tmp_path / "out.mp4")
    assert len(got) == 40
    canvas, levels = (visuals.Canvas(160, 90, "glow", 0.5), visuals.Levels(measured, 1.0))
    for k in (10, 32):  # 0.5 s: low notes in the middle; 1.6 s: higher ones further out
        want = canvas.draw(levels.at(k / 20)).astype(int)
        small = got[k].reshape(90, 2, 160, 2, 3).mean(axis=(1, 3))
        other = canvas.draw(levels.at(2.1 - k / 20)).astype(int)
        assert np.abs(small - want).mean() < 4 < np.abs(small - other).mean()


def test_an_animation_that_fails_is_not_a_finished_video(tmp_path):
    (tmp_path / "levels.bin").write_bytes(b"something else entirely")
    with pytest.raises(media.MediaError, match="not a file with sound levels"):
        export.make_video(job(tmp_path, style="glow", levels=tmp_path / "levels.bin"), OPTS,
                          tmp_path / "out.mp4", lambda done: None)


def clip(path, seconds, color="red", size="64x36"):
    subprocess.run([media.ffmpeg_exe(), "-v", "error", "-f", "lavfi", "-i",
                    f"color=c={color}:s={size}:r=10:d={seconds}", "-f", "lavfi", "-i",
                    f"sine=d={seconds}", "-pix_fmt", "yuv420p", str(path)], check=True)
    return path


def test_an_exported_video_repeats_a_short_video_and_shows_a_picture_sharp(tmp_path):
    half = clip(tmp_path / "red.mp4", 0.5)
    black = clip(tmp_path / "black.mp4", 0.5, "black")
    both = tmp_path / "both.mp4"
    subprocess.run([media.ffmpeg_exe(), "-v", "error", "-i", str(half), "-i", str(black),
                    "-filter_complex", "[0:v][1:v]concat=n=2", str(both)], check=True)
    export.make_video(job(tmp_path, video=both, loop=True), OPTS, tmp_path / "a.mp4",
                      lambda done: None)
    red = frames(tmp_path / "a.mp4")[:, 5, 5, 0]
    assert [bool(red[k] > 80) for k in (5, 15, 25, 35)] == [True, False, True, False]

    picture = tmp_path / "half.png"
    im = Image.new("RGB", (320, 180), "white")
    im.paste("black", (0, 0, 160, 180))
    im.save(picture)
    export.make_video(job(tmp_path, picture=picture), OPTS, tmp_path / "b.mp4",
                      lambda done: None)
    row = frames(tmp_path / "b.mp4")[5][5, :, 0]
    assert row[150] < 25 and row[170] > 120  # a blurred one would be grey there


# ---------- choosing, and files of the user's own ---------------------------------------

@pytest.fixture
def songs(service, tone_mp3, tmp_path):
    out = []
    for n in range(2):
        path = shutil.copy(tone_mp3, tmp_path / f"song {n}.mp3")
        s = service.add_file(Path(path), enqueue=False)
        folder = service.song_dir(s["id"])
        folder.mkdir(parents=True)
        for name in ("vocals.mp3", "instrumental.mp3"):
            shutil.copy(tone_mp3, folder / name)
        out.append(s["id"])
    return out


def shown(service, song_id):
    return service.get_song(song_id)["background_now"]["id"]


def test_one_song_or_all_songs(service, songs):
    a, b = songs
    assert shown(service, a) in visuals.STYLES  # audio-only MP3s get an animation by default
    got = service.set_background(a, "aurora")
    assert (got["now"], got["own"], got["for_all"]) == ("aurora", True, "original")
    assert shown(service, b) in visuals.STYLES
    service.set_background(b, "stars", for_all=True)
    assert [shown(service, s) for s in songs] == ["stars", "stars"]  # really all
    assert not service.backgrounds(a)["own"]
    service.set_background(a, brightness=0.7)
    assert service.get_song(b)["background_now"]["brightness"] == 0.7
    for wrong, status in (("nope", 404), (None, 400)):
        with pytest.raises(ServiceError) as err:
            service.set_background(a, wrong)
        assert err.value.status == status


def test_audio_only_songs_get_random_background_while_video_songs_keep_original(
    service, songs, tmp_path
):
    audio_id, other_audio = songs
    video_path = clip(tmp_path / "mv.mp4", 1.0)
    video_song = service.add_file(video_path, enqueue=False)
    video_id = video_song["id"]

    # Video songs keep their original music video when global setting is "original".
    assert service.get_song(video_id, fresh_background=True)["background_now"]["id"] == "original"

    # Audio-only MP3s pick an animation (never original or plain) and stay consistent across
    # picker, brightness changes, and export until the next play.
    first = service.get_song(audio_id, fresh_background=True)["background_now"]["id"]
    assert first in visuals.STYLES
    assert service.backgrounds(audio_id)["now"] == first
    assert service.set_background(audio_id, brightness=0.55)["now"] == first

    # Playing again (or playing another MP3) picks a fresh random background without repeating
    # the last one immediately.
    next_play = service.get_song(audio_id, fresh_background=True)["background_now"]["id"]
    assert next_play in visuals.STYLES and next_play != first
    other_pick = service.get_song(other_audio, fresh_background=True)["background_now"]["id"]
    assert other_pick in visuals.STYLES and other_pick != next_play

    # Explicit per-song override (even "plain" or "original") is always honored.
    service.set_background(audio_id, "plain")
    assert service.get_song(audio_id, fresh_background=True)["background_now"]["id"] == "plain"
    service.set_background(audio_id, "original")
    assert service.get_song(audio_id, fresh_background=True)["background_now"]["id"] == "original"

    # Via HTTP API: ?play=1 picks a fresh background for audio-only songs, not for video songs.
    service.set_background(audio_id, "original", for_all=True)
    with TestClient(server.create_app(service, start_pipeline=False)) as c:
        v = c.get(f"/api/songs/{video_id}?play=1").json()["background_now"]["id"]
        assert v == "original"
        a1 = c.get(f"/api/songs/{audio_id}?play=1").json()["background_now"]["id"]
        assert a1 in visuals.STYLES
        assert c.get(f"/api/backgrounds?song_id={audio_id}").json()["now"] == a1
        a2 = c.get(f"/api/songs/{audio_id}?play=1").json()["background_now"]["id"]
        assert a2 in visuals.STYLES and a2 != a1


def picture(fmt="PNG", size=(40, 20), orientation=None):
    im, out = Image.new("RGB", size, "blue"), io.BytesIO()
    exif = Image.Exif()
    if orientation:
        exif[0x0112] = orientation
    im.save(out, fmt, exif=exif)
    out.seek(0)
    return out


def test_a_picture_is_turned_and_made_smaller(service, data_dir):
    service.settings.update({"background_max_height": 360})
    got = service.add_background("my dog.jpg", picture("JPEG", (3000, 1500), orientation=6))
    assert (got["label"], got["kind"], got["notice"]) == ("my dog", "picture", None)
    with Image.open(service.background_file(got["id"])) as im:
        assert im.format == "JPEG" and im.size == (180, 360)  # upright, as the phone was held
    assert service.background_file(got["id"], thumb=True).stat().st_size > 100


def test_what_moves_becomes_a_silent_video_for_every_tv(service, tmp_path):
    gif = io.BytesIO()
    shots = [Image.new("RGB", (41, 21), (n * 20, 0, 0)) for n in range(10)]
    shots[0].save(gif, "GIF", save_all=True, append_images=shots[1:], duration=100)
    gif.seek(0)
    service.settings.update({"background_max_seconds": 1})
    long = clip(tmp_path / "long.mp4", 3)
    with long.open("rb") as fh:
        added = [service.add_background("a.gif", gif), service.add_background("long.mov", fh)]
    for got in added:
        path = service.background_file(got["id"])
        assert got["kind"] == "loop" and media.plays_everywhere(path)
        assert media.length(path) == pytest.approx(1.0, abs=0.15)
        with pytest.raises(media.MediaError, match="No audio"):
            media.probe(path)
    assert added[0]["notice"] is None and "first 1 seconds" in added[1]["notice"]


def test_other_files_are_refused_and_leave_nothing(service, tone_mp3, caplog):
    for name, data in (("a.jpg", io.BytesIO(b"hello")), ("a.mp3", tone_mp3.open("rb"))):
        with data, pytest.raises(ServiceError, match="can't be used"):
            service.add_background(name, data)
    assert service.db.backgrounds() == [] and list(service.backgrounds_dir.iterdir()) == []
    assert sum(r.levelname == "ERROR" for r in caplog.records) == 2


def test_deleting_one_that_is_used(service, songs):
    a, b = songs
    mine, other = (service.add_background("x.png", picture())["id"] for _ in range(2))
    service.set_background(a, mine, for_all=True)
    service.set_background(b, other)
    service.db.add_export("e1", a, 0.0, 0, 1, mine, 0.4)
    with pytest.raises(ServiceError, match="being made"):
        service.delete_background(mine)
    service.db.update_export("e1", status="done")
    service.delete_background(mine)
    assert service.settings["background"] == "original"
    assert shown(service, a) in (*visuals.STYLES, other) and shown(service, b) == other
    service.delete_background(other)
    assert shown(service, b) in visuals.STYLES and list(service.backgrounds_dir.iterdir()) == []


def test_a_background_that_is_gone_is_said(service, songs, caplog):
    service.settings.update({"background": "0123456789"})  # an old settings file
    got = service.get_song(songs[0])["background_now"]
    assert got["id"] == "original" and "gone" in got["notice"]
    assert any(getattr(r, "fallback", False) for r in caplog.records)


def test_levels_are_made_once_and_again_for_new_stems(service, songs, monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(visuals, "measure", lambda *stems: calls.append(1) or b"KLV1 rest")
    first = service.levels(songs[0])
    assert service.levels(songs[0]) == first and len(calls) == 1
    stem = service.song_dir(songs[0]) / "vocals.mp3"
    later = first.stat().st_mtime + 10
    os.utime(stem, (later, later))
    service.levels(songs[0])
    assert len(calls) == 2
    stem.unlink()
    with pytest.raises(ServiceError, match="not ready"):
        service.levels(songs[0])


def test_moods_of_the_measured_songs_are_read_once(service, songs, measured, monkeypatch, caplog):
    path = service.song_dir(songs[0]) / "levels.bin"
    path.write_bytes(measured)
    for song in songs:
        service.db.update_song(song, status="ready")
    assert service.moods() == {songs[0]: visuals.mood(measured)}
    assert any(getattr(r, "fallback", False) for r in caplog.records)  # the songs without one
    reads = []
    monkeypatch.setattr(visuals, "mood", lambda data: reads.append(1) or {"e": 1})
    service.moods()
    assert not reads
    later = path.stat().st_mtime + 10
    os.utime(path, (later, later))  # measured again
    assert service.moods() == {songs[0]: {"e": 1}} and len(reads) == 1


def test_a_video_is_made_with_what_the_player_showed_when_it_was_asked_for(service, songs):
    class Exporter:
        def wake(self):
            pass

    service.exporter = Exporter()
    a = songs[0]
    service.db.save_lyrics(a, Lyrics([Line([Word("a", 0.5, 1.0)])]).to_dict(), "human", None,
                           None, None)
    service.set_background(a, "pulse", brightness=0.6)
    first = service.start_export(a, 0.2)
    assert service.start_export(a, 0.2)["id"] == first["id"]
    mine = service.add_background("x.png", picture())["id"]
    service.set_background(a, mine, brightness=0.3)
    second = service.start_export(a, 0.2)
    assert second["id"] != first["id"] and second["background_label"] == "x"
    made, opts, _ = service.export_job(service.db.export(first["id"]))
    assert (made.style, made.picture, opts.brightness) == ("pulse", None, 0.6)
    assert made.levels.read_bytes()[:4] == visuals.MAGIC
    made, opts, _ = service.export_job(service.db.export(second["id"]))
    assert (made.style, made.picture, made.blur, opts.brightness) == (
        None, service.background_file(mine), False, 0.3)


def test_api_shows_files_and_tells_open_players(service, songs, monkeypatch):
    sent = []
    monkeypatch.setattr(server.Remote, "publish", lambda self, m: sent.append(m) or 0)
    with TestClient(server.create_app(service, start_pipeline=False)) as c:
        mine = c.post("/api/backgrounds", files={"file": ("a b.png", picture())}).json()
        assert c.get(mine["url"]).headers["content-type"] == "image/jpeg"
        assert c.get(mine["thumb"]).status_code == 200
        url = f"/api/songs/{songs[0]}/background"
        assert c.put(url, json={"background": mine["id"]}).json()["now"] == mine["id"]
        assert sent == [{"action": "background"}]
        assert c.get(f"/media/{songs[0]}/levels").content[:4] == visuals.MAGIC
        for choice in c.get("/api/backgrounds").json()["choices"]:
            if choice["thumb"]:
                assert c.get(choice["thumb"]).status_code == 200
        assert c.delete(f"/api/backgrounds/{mine['id']}").status_code == 200
        assert len(sent) == 2 and c.get(mine["url"]).status_code == 404


# ---------- updates from earlier versions -----------------------------------------------

def test_a_library_and_settings_of_an_earlier_version(data_dir):
    data_dir.mkdir(parents=True)
    path = data_dir / "karaoke.db"
    DB(path)
    with sqlite3.connect(path) as c:  # as it was before there were backgrounds
        c.execute("ALTER TABLE songs DROP COLUMN background")
        c.execute("ALTER TABLE exports DROP COLUMN background")
        c.execute("ALTER TABLE exports DROP COLUMN brightness")
        c.execute("DROP TABLE backgrounds")
    c.close()
    db = DB(path)
    db.add_song("s", "t", None, "/x.mp3", None, False, 1.0, "ready")
    db.add_export("e", "s", 0.1, 0, 1, "aurora", 0.4)
    assert db.song("s")["background"] is None and db.export("e")["background"] == "aurora"
    data_dir.mkdir(exist_ok=True)
    (data_dir / "settings.json").write_text(json.dumps({"export_brightness": 0.25}))
    assert Settings()["background_brightness"] == 0.25


def test_the_animations_of_earlier_versions_show_their_replacements(data_dir):
    from karaoke.config import Settings
    from karaoke.db import DB
    data_dir.mkdir(exist_ok=True)
    (data_dir / "settings.json").write_text('{"background": "ring", "web_background": "waves"}')
    s = Settings()
    assert (s["background"], s["web_background"], s.load_warnings) == ("pulse", "aurora", [])
    db = DB(data_dir / "k.db")
    db.add_song("s", "s", None, "/s.mp3", None, False, 1.0, "ready")
    db.update_song("s", background="bars")
    assert DB(data_dir / "k.db").song("s")["background"] == "glow"
