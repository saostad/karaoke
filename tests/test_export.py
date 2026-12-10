"""Save as video: what it shows (screens.py, compared with the player's own rules), the file
ffmpeg makes, and the jobs (export.py, service, API)."""

import json
import math
import random
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from karaoke import export, media, server
from karaoke.lyrics import Line, Lyrics, Word
from karaoke.screens import CURRENT, EM, NEXT, PAST, ScreenOptions, Timeline, ass
from karaoke.service import ServiceError

APP_JS = Path(__file__).resolve().parent.parent / "karaoke" / "static" / "app.js"
LOOK = ScreenOptions(lead_in=1.5, clear_gap=5.0, clear_after=2.0, countdown=3,
                     countdown_min_gap=6.0)


def line(text, start, end):
    words = text.split()
    at = np.linspace(start, end, len(words) + 1)
    return Line([Word(w, float(a), float(b))
                 for w, a, b in zip(words, at, at[1:], strict=False)])


# What viewPlayer's tick() shows: the line, the countdown, and whether the line has left.
PLAYER = r"""
const src = require("fs").readFileSync(process.argv[1], "utf8").replace(/\r\n/g, "\n");
const grab = (name) => {
  const at = src.indexOf(`function ${name}(`);
  if (at < 0) throw new Error(`${name} not found in app.js`);
  return src.slice(at, src.indexOf("\n}\n", at) + 2);
};
const names = ["breakCues", "countdownAt", "lineShowTimes", "lineClearTimes"];
const f = new Function(`${names.map(grab).join("\n")}; return { ${names} };`)();
const songs = JSON.parse(require("fs").readFileSync(0, "utf8"));
console.log(JSON.stringify(songs.map(({ lines, times, o }) => {
  const cues = o.countdown ? f.breakCues(lines, o.countdown_min_gap) : new Set();
  const show = f.lineShowTimes(lines, cues, o.lead_in);
  const clear = f.lineClearTimes(lines, o.clear_gap, o.clear_after);
  return times.map((t) => {
    let idx = -1;
    for (let i = 0; i < lines.length; i++) { if (show[i] <= t) idx = i; else break; }
    const count = o.countdown ? f.countdownAt(lines, cues, t, o.countdown)?.n || 0 : 0;
    return [idx, count, t >= clear[idx]];
  });
})));
"""


def test_shows_the_same_as_the_player_at_every_moment():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed: cannot run the player's JavaScript")
    rnd = random.Random(5)
    songs, mine = [], []
    for n in range(30):
        at, lines = rnd.choice([0.0, 2.0, 9.0]), []
        for _ in range(12):
            end = at + rnd.uniform(0.5, 6)
            lines.append(line("یک دو سه", at, end))
            at = end + rnd.choice([-0.2, 0.0, 0.4, 2.0, 5.5, 9.0, 20.0])
        opts = LOOK if n % 3 else ScreenOptions(0.0, 0.0, 2.0, 0, 6.0)
        times = [rnd.uniform(0, at + 5) for _ in range(150)]
        songs.append({"lines": [{"start": ln.start, "end": ln.end} for ln in lines],
                      "times": times, "o": vars(opts)})
        tl = Timeline(Lyrics(lines), opts)
        screens = tl.screens(0.0, at + 5)
        assert all(a.end == b.start for a, b in zip(screens, screens[1:], strict=False))
        for_song = []
        for t in times:
            s = next(s for s in screens if s.start <= t < s.end)
            for_song.append([s.line, s.count, s.line >= 0 and t >= tl.clear[s.line]])
        mine.append(for_song)
    out = subprocess.run([node, "-e", PLAYER, str(APP_JS)], input=json.dumps(songs),
                         capture_output=True, text=True, encoding="utf-8", check=True)
    assert mine == json.loads(out.stdout)


def test_lyrics_cannot_break_the_subtitles():
    text = ass(Lyrics([line(r"a{\fs900} b\Nc", 1, 2)]), LOOK, 5.0, title="x{y}\nDialogue: z")
    body = text.split("[Events]")[1]
    assert r"\fs900}" not in body and "a(⧵fs900)" in body and "b⧵Nc" in body
    assert all(ln.startswith(("Format:", "Dialogue: 0,")) for ln in body.strip().splitlines())


def test_the_sync_setting_moves_the_lyrics_and_not_their_speed():
    def sung(offset):
        rows = [r for r in ass(Lyrics([line("یک دو", 2, 4)]), LOOK, 9.0, offset).splitlines()
                if r"\kf" in r]
        return rows[0].split(",")[1], rows[0].count(r"\kf100")

    assert sung(0.0) == ("0:00:00.50", 2)
    assert sung(1.0) == ("0:00:01.50", 2)
    # 3 s earlier: the song starts in the middle of the line, with the first word sung.
    rows = ass(Lyrics([line("یک دو", 2, 4)]), LOOK, 9.0, -3.0)
    assert r"{\kf0}یک {\kf100}دو" in rows


def test_lines_glide_from_where_they_were():
    lines = Lyrics([line("یک دو", 1, 2), line("سه چهار", 2, 3), line("پنج شش", 3, 4)])
    glide = ScreenOptions(1.5, 5.0, 2.0, 0, 6.0, scroll=0.4)

    def rows(opts):
        """(from, to) font size of every line with words, when the second one becomes current."""
        (text,) = [r for r in ass(lines, opts, 9.0).splitlines() if r"\kf50}سه" in r]
        parts = [p for p in text.split(r"\N") if r"\h" not in p]
        sizes = [re.findall(r"\\fs(\d+)", p) for p in parts]
        return [(int(s[0]), int(s[-1])) for s in sizes]

    big, small, past = (round(px * EM) for px in (CURRENT, NEXT, PAST))
    assert rows(glide) == [(big, past), (small, big), (small, small)]
    assert rows(LOOK) == [(past, past), (big, big), (small, small)]  # 0: at once
    body = ass(lines, glide, 9.0).split("[Events]")[1]
    assert r"\fs0" not in body  # libass would show those lines at full size
    # A screen shorter than the glide: it is over when the next one starts from there.
    quick = Lyrics([line("یک", 1, 1.1), line("دو", 1.1, 1.2), line("سه", 1.2, 2)])
    assert r"\t(0,100,0.6,\fs" in ass(quick, glide, 3.0)


# ---------- the file ------------------------------------------------------------------

def tone(path, hz, seconds=4.0, level=0.2):
    t = np.arange(int(seconds * 44100)) / 44100
    wave = (level * np.sin(2 * np.pi * hz * t)).astype(np.float32)
    media.encode(np.stack([wave, wave], 1), 44100, path, 192)
    return path


def frame(video, at, tmp_path):
    out = tmp_path / "frame.png"
    subprocess.run([media.ffmpeg_exe(), "-v", "error", "-y", "-ss", str(at), "-i", str(video),
                    "-frames:v", "1", str(out)], check=True)
    with Image.open(out) as im:
        return np.asarray(im.convert("RGB")).astype(int)


def columns(picture, color):
    """Where (x) the picture has pixels of about this color. In blocks of 2x2: video keeps
    colors only that fine, so single pixels at the edge of a yellow letter are almost white."""
    h, w = picture.shape[:2]
    blocks = picture.reshape(h // 2, 2, w // 2, 2, 3).mean(axis=(1, 3))
    return 2 * np.nonzero((np.abs(blocks - color).max(axis=2) < 60).any(axis=0))[0]


WHITE, YELLOW = (243, 238, 254), (253, 224, 71)


def test_the_video_has_the_chosen_sound_and_words_that_fill_from_the_right(tmp_path):
    clip = tmp_path / "it's a [clip], 100%.mp4"  # a name ffmpeg's filters would trip over
    subprocess.run([media.ffmpeg_exe(), "-v", "error", "-f", "lavfi", "-i",
                    "color=c=white:s=160x120:r=25:d=2", "-pix_fmt", "yuv420p", str(clip)],
                   check=True)
    job = export.Job(
        title="عنوان", artist="", duration=4.0, video=clip, loop=False, picture=None, blur=False,
        style=None, levels=None,
        instrumental=tone(tmp_path / "i.mp3", 400), vocals=tone(tmp_path / "v.mp3", 1000),
        singer=0.25, lyrics=Lyrics([line("مممممممم", 1.0, 3.0)]), offset=0.0)
    opts = export.Options(height=360, brightness=0.2, crf=20, audio_kbps=128, still_fps=30,
                          title_seconds=0.0, visual_width=320, visual_strength=1.0, screens=LOOK)
    out, steps, procs = tmp_path / "out.mp4", [], []
    export.make_video(job, opts, out, steps.append, procs.append)
    assert procs[0].returncode == 0 and steps == sorted(steps) and steps[-1] > 0.9
    info = media.probe(out)
    assert info.has_video and info.title == "عنوان"
    assert info.duration == pytest.approx(4.0, abs=0.1)  # the sound's; the clip has 2 s
    assert media.plays_everywhere(out)

    before, half, done = (frame(out, t, tmp_path) for t in (0.9, 2.0, 3.2))
    assert before.shape == (360, 640, 3)
    assert len(columns(before, WHITE)) and not len(columns(before, YELLOW))
    white, yellow = columns(half, WHITE), columns(half, YELLOW)
    middle = (white.min() + yellow.max()) / 2
    assert yellow.min() > middle - 30 and white.max() < middle + 30
    assert len(columns(done, YELLOW)) and not len(columns(done, WHITE))
    corner = before[:20, :20].mean()  # the white clip, darkened
    assert corner == pytest.approx(0.2 * 255 + 0.8 * 17, abs=8)

    sound = media.decode(out, 44100, 2)[22050:66150, 0]
    level = np.abs(np.fft.rfft(sound)) / len(sound) * 2
    assert level[400] == pytest.approx(0.2, rel=0.1)
    assert level[1000] == pytest.approx(0.05, rel=0.15)


@pytest.mark.parametrize("cover", [True, False])
def test_a_song_without_a_video_gets_a_background(tmp_path, cover):
    picture = None
    if cover:
        picture = tmp_path / "cover.jpg"
        Image.new("RGB", (50, 80), (200, 40, 40)).save(picture)
    export.background(picture, 320, 180, 0.5, tmp_path / "b.png", blur=True)
    with Image.open(tmp_path / "b.png") as im:
        got = np.asarray(im).astype(int)
    assert got.shape == (180, 320, 3)
    if cover:
        assert got[90, 160] == pytest.approx([107, 25, 33], abs=4)
    else:
        assert tuple(got[0, 0]) == export.BACKGROUND and got[179, 160, 2] > 50


# ---------- the jobs ------------------------------------------------------------------

@pytest.fixture
def song(service, tone_mp3, tmp_path):
    service.settings.update({"export_dir": str(tmp_path / "videos"), "export_height": 360})
    s = service.add_file(tone_mp3, enqueue=False)
    folder = service.song_dir(s["id"])
    folder.mkdir(parents=True)
    for name in ("vocals.mp3", "instrumental.mp3"):
        shutil.copy(tone_mp3, folder / name)
    service.db.save_lyrics(s["id"], Lyrics([line("یک دو", 0.5, 1.5)]).to_dict(), "aligner", "m",
                           None, None)
    service.db.update_song(s["id"], status="ready")
    return service.db.song(s["id"])


@pytest.fixture
def exporter(service):
    ex = export.Exporter(service)
    yield ex
    ex.stop()


def wait(service, export_id, *statuses):
    """Until the job has one of these (it runs in a thread); up to 60 s, for a slow CI runner."""
    for _ in range(6000):
        row = service.db.export(export_id)
        if row["status"] in statuses:
            return row
        time.sleep(0.01)
    raise AssertionError(f"still {row}")


def fake_make(monkeypatch, behave):
    made = []

    def make_video(job, opts, out, progress, started):
        made.append(job)
        behave(out, started)

    monkeypatch.setattr(export, "make_video", make_video)
    return made


class FakeProc:
    def __init__(self):
        self.killed = threading.Event()

    def kill(self):
        self.killed.set()


def until_killed(out, started):
    out.write_bytes(b"half")
    proc = FakeProc()
    started(proc)
    assert proc.killed.wait(10)
    raise media.MediaError("killed")


def test_from_the_button_to_the_downloaded_file(service, song):
    app = server.create_app(service, start_pipeline=False)
    service.exporter.start()
    try:
        with TestClient(app) as c:
            url = f"/api/songs/{song['id']}/exports"
            got = c.post(url, json={"singer": 0.15, "offset_ms": -200}).json()
            done = wait(service, got["id"], "done", "error")
            assert done["status"] == "done", done["error"]
            (row,) = c.get(url).json()["exports"]
            assert row["file"] == "Artist - Song Title (karaoke, singer 15%).mp4"
            assert (row["singer"], row["offset_ms"], row["progress"]) == (0.15, -200, 1.0)
            res = c.get(f"/api/exports/{row['id']}/file")
            assert res.headers["content-disposition"].startswith("attachment")
            assert len(res.content) == row["size"] and res.content[4:8] == b"ftyp"
            folder = Path(service.settings["export_dir"])
            assert [p.name for p in folder.iterdir()] == [row["file"]]  # nothing unfinished
            assert c.delete(f"/api/exports/{row['id']}").status_code == 200
            assert not list(folder.iterdir()) and c.get(url).json()["exports"] == []
            assert c.delete(f"/api/exports/{row['id']}").status_code == 404
    finally:
        service.exporter.stop()


@pytest.mark.parametrize("body", [{}, {"singer": "loud"}, {"singer": 1.5}, {"singer": math.nan},
                                  {"singer": 0.5, "offset_ms": 99999}])
def test_wrong_requests_are_refused(service, song, exporter, body):
    with pytest.raises(ServiceError) as err:
        service.start_export(song["id"], body.get("singer"), body.get("offset_ms"))
    assert err.value.status == 400 and service.db.exports(song["id"]) == []


def test_a_song_that_is_not_ready_is_refused(service, song, exporter):
    service.db.save_lyrics(song["id"], {"lines": [{"words": [{"text": "یک"}]}]}, "human", None,
                           None, None)
    with pytest.raises(ServiceError, match="being timed"):
        service.start_export(song["id"], 0)
    (service.song_dir(song["id"]) / "vocals.mp3").unlink()
    with pytest.raises(ServiceError, match="not ready"):
        service.start_export(song["id"], 0)


def test_pressing_twice_makes_one_video_and_a_second_one_gets_its_own_name(
        service, song, exporter, monkeypatch):
    fake_make(monkeypatch, lambda out, started: out.write_bytes(b"x"))
    a = service.start_export(song["id"], 0.5)
    assert service.start_export(song["id"], 0.5)["id"] == a["id"]
    assert service.start_export(song["id"], 0.6)["id"] != a["id"]
    exporter.start()
    wait(service, a["id"], "done")
    b = service.start_export(song["id"], 0.5)
    files = {Path(wait(service, i, "done")["path"]).name for i in (a["id"], b["id"])}
    assert files == {"Artist - Song Title (karaoke, singer 50%).mp4",
                     "Artist - Song Title (karaoke, singer 50%) (1).mp4"}


def test_cancel_stops_it_and_the_next_one_is_made(service, song, exporter, monkeypatch):
    def behave(out, started):
        if len(made) == 1:
            until_killed(out, started)
        out.write_bytes(b"x")

    made = fake_make(monkeypatch, behave)
    first, second = (service.start_export(song["id"], v)["id"] for v in (0.1, 0.2))
    exporter.start()
    wait(service, first, "running")
    with pytest.raises(ServiceError, match="being made"):
        service.delete_song(song["id"])
    service.delete_export(first)
    wait(service, second, "done")
    assert [j.singer for j in made] == [0.1, 0.2] and service.db.export(first) is None
    assert len(list(Path(service.settings["export_dir"]).iterdir())) == 1


def test_stopping_the_server_stops_it_and_the_next_start_makes_it(service, song, exporter,
                                                                 monkeypatch):
    fake_make(monkeypatch, until_killed)
    e = service.start_export(song["id"], 0.1)
    exporter.start()
    wait(service, e["id"], "running")
    exporter.stop()
    assert service.db.export(e["id"])["error"] is None
    fake_make(monkeypatch, lambda out, started: out.write_bytes(b"x"))
    again = export.Exporter(service)
    again.start()
    try:
        wait(service, e["id"], "done")
    finally:
        again.stop()


@pytest.mark.parametrize(("error", "shown"), [
    (media.MediaError("av_interleaved_write_frame(): No space left on device"), "disk is full"),
    (PermissionError(13, "Permission denied"), "Choose another one in Settings"),
    (RuntimeError("secret detail"), "could not be made"),
])
def test_a_failure_is_shown_and_logged(service, song, exporter, monkeypatch, caplog, error,
                                       shown):
    def behave(out, started):
        raise error

    fake_make(monkeypatch, behave)
    e = service.start_export(song["id"], 0.1)
    exporter.start()
    got = wait(service, e["id"], "error")["error"]
    assert shown in got and "secret" not in got
    assert any(r.levelname == "ERROR" and r.export_id == e["id"] for r in caplog.records)


def test_a_deleted_song_leaves_its_videos(service, song, exporter, monkeypatch):
    fake_make(monkeypatch, lambda out, started: out.write_bytes(b"x"))
    e = service.start_export(song["id"], 0.1)
    exporter.start()
    path = Path(wait(service, e["id"], "done")["path"])
    service.delete_song(song["id"])
    assert path.exists()


def test_an_ffmpeg_without_subtitles_is_passed_over(monkeypatch):
    real = media.ffmpeg_with_subtitles()
    monkeypatch.setattr(media, "_subtitles", None)
    monkeypatch.setattr(media, "ffmpeg_exe", lambda: shutil.which("git") or "git")
    monkeypatch.setattr(media, "_bundled_ffmpeg", lambda: real)
    assert media.ffmpeg_with_subtitles() == real
