"""The player on a TV (karaoke/static/app.js), run with node: the sound decoded in pieces, and
the video kept with it. A TV has little memory, and jumping in a video takes it long."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from karaoke import media
from karaoke.config import FIELDS_BY_KEY

HERE = Path(__file__).resolve().parent
APP_JS = HERE.parent / "karaoke" / "static" / "app.js"


def run(what, **data):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed: cannot run the player's JavaScript")
    out = subprocess.run([node, str(HERE / "tv_player_sim.js"), str(APP_JS), what,
                          json.dumps(data)],
                         capture_output=True, text=True, encoding="utf-8", check=True)
    return json.loads(out.stdout)


@pytest.mark.parametrize("seconds", [1.0, 3.21])
def test_reads_the_mp3_files_karaoke_writes(tmp_path, seconds):
    samples = int(seconds * 44100)
    stem = tmp_path / "vocals.mp3"
    media.encode(np.zeros((samples, 2), np.float32), 44100, stem, 192)
    got = run("frames", file=str(stem))
    assert got["samples"] == samples  # exactly the song, without the encoder's silence
    assert got["rate"] == 44100 and got["end"] == stem.stat().st_size


def check_joins(got, begin, samples):
    """Every sample of the song at its time, each piece running into the next."""
    plays = got["plays"][::2]  # both tracks are the same
    at = begin
    for p in plays:
        assert p["from"] == pytest.approx(at, abs=0.01)
        assert (p["when"] - got["startedAt"]) * 44100 == pytest.approx(at, abs=0.01)
        assert p["fits"] and (p["warmup"] >= 3 * 1152 or at < got["piece"])
        at = (at // got["piece"] + 1) * got["piece"]
        end = p["from"] + p["length"]
        assert end == pytest.approx(min(at + 441, samples), abs=0.01)
    assert end == pytest.approx(samples, abs=0.01)


def test_a_long_song_plays_in_full_with_a_few_pieces_in_memory():
    got = run("song", seconds=600, decode={})
    check_joins(got, 0, 600 * 44100)
    assert got["ended"] and not got["playing"] and not got["errors"]
    assert got["late"] == got["holds"] == 0
    assert got["most"] <= 5  # of 60; a decoded piece is 7 MB


def test_moving_in_the_song_starts_at_the_right_place():
    # Twice in a row, as with a held button: the second comes while the first is starting.
    got = run("song", seconds=60, decode={}, seeks=[[5, 33.3]])
    check_joins(got, round(33.3 * 44100), 60 * 44100)
    assert got["ended"]


def test_the_song_waits_for_a_piece_that_is_late():
    got = run("song", seconds=60, decode={"2": 25})
    assert got["holds"] == 1 and got["late"] == 0
    check_joins(got, 0, 60 * 44100)


def test_pieces_that_come_late_play_where_the_song_is_not_over_it():
    # In the background, Android wakes the page once a minute: the pieces for that minute come
    # late. They must not all play at once, from their own start, over the rest of the song.
    got = run("song", seconds=180, decode={}, throttle=[20, 140, 60])
    assert got["ended"] and not got["errors"]
    plays = got["plays"][::2]  # both tracks are the same
    for p in plays:  # each sample is heard at its own time in the song
        assert (p["heard"] - got["startedAt"]) * 44100 == pytest.approx(p["from"], abs=1)
    pairs = list(zip(plays, plays[1:], strict=False))
    for a, b in pairs:  # one after the other, at most the fade between them
        assert a["from"] + a["length"] <= b["from"] + 441 + 1
    missed = sum(b["from"] - (a["from"] + a["length"] - 441) for a, b in pairs)
    assert missed > 60 * 44100  # what played while nobody was there to schedule it is skipped


def test_video_catches_up_when_jumping_takes_the_tv_long():
    # It used to jump again as soon as a jump was done, and showed a frame per second.
    got = run("video", seconds=40, jump=1.4, speed=1)
    assert got["jumps"] <= 3 and got["shown"] > 0.85
    assert abs(got["behind"]) < 0.15


def test_video_the_tv_is_too_slow_for_still_moves():
    got = run("video", seconds=120, jump=1.4, speed=0.5)
    assert got["shown"] > 0.85


# ---------- the song list ---------------------------------------------------------------

def test_the_dpad_walks_through_the_rows_of_songs():
    """4, 4 and 1 ready songs, then 3 that are being prepared."""
    rows = [4, 4, 1, 3]
    assert run("grid", rows=rows, **{"from": 1}, press=["right", "right", "right", "down"]) == \
        [2, 3, -1, 7]  # stops at the end of a row
    # A short row is not skipped for a box further down that is right below.
    assert run("grid", rows=rows, **{"from": 7}, press=["down", "down", "right", "up"]) == \
        [8, 9, 10, 8]
    assert run("grid", rows=rows, **{"from": 11}, press=["down", "up", "left", "up", "up", "up"]) \
        == [-1, 8, -1, 4, 0, -1]


def test_english_words_fill_from_the_left_on_every_screen():
    css = (APP_JS.parent / "style.css").read_text("utf-8")
    fills = re.findall(r"\.current \.w \{ background: linear-gradient\((.*?), var\(--(?:sung|tv)",
                       css)
    assert fills == ["var(--from, to left)"] * 2  # computer and phone; TV


def test_a_late_answer_does_not_replace_a_newer_one():
    assert run("typing", typed=[["g", 40], ["go", 1]]) == ["go"]


def test_singer_buttons_take_small_steps_when_the_voice_is_low():
    steps = FIELDS_BY_KEY["singer_steps"].default
    up = [1, 5, 10, 15, 20, 25, 30, 40, 50, 60, 70, 80, 90, 100]
    assert run("singer", steps=steps, press=[1] * 15, **{"from": 0}) == [*up, 100]
    down = [*up[-2::-1], 0, 0]
    assert run("singer", steps=steps, press=[-1] * 15, **{"from": 100}) == down
    # from a place between two stops, set with the slider
    assert run("singer", steps=steps, press=[1, -1, -1], **{"from": 12}) == [15, 10, 5]
    assert run("singer", steps="5, 20", press=[-1, 1, 1, 1], **{"from": 2}) == [2, 5, 20, 20]


def test_songs_start_a_few_seconds_before_the_singing():
    before = FIELDS_BY_KEY["skip_intro_seconds"].default
    assert FIELDS_BY_KEY["skip_intro"].default is True and before == 10.0

    def line(*starts):
        return {"words": [{"text": "la", "start": t, "end": t + 0.5} for t in starts]}

    intro = [line(), line(42.0, 43.0), line(50.0)]  # the first line has no words
    songs = [
        {"lines": intro, "offset_ms": 0, "skip": True, "before": before},
        {"lines": intro, "offset_ms": 500, "skip": True, "before": before},  # Sync: later
        {"lines": intro, "offset_ms": 0, "skip": False, "before": before},
        {"lines": [line(3.0)], "offset_ms": 0, "skip": True, "before": before},  # sung at once
        {"lines": [], "offset_ms": 0, "skip": True, "before": before},  # no lyrics
        {"lines": intro, "offset_ms": 0, "skip": True, "before": 0},
    ]
    assert run("intro", songs=songs) == [32.0, 32.5, 0, 0, 0, 42.0]


def test_the_radio_ends_at_silence_and_cancels_the_fade_when_switched_off():
    song = dict(seconds=240, decode={}, radio=[183000, 187000])
    out = run("song", **song, until=190, restarts=[])
    assert out["ended"] and 187 <= out["endAt"] < 187.3
    plan = out["volume"][0]
    assert [(round(t - plan["sound"], 2), v) for _, v, t in plan["plan"][-9::2]] == [
        (183, 1), (184, .84375), (185, .5), (186, .15625), (187, 0)]
    for change in ({"off": 185}, {"seeks": [[10, 190]]}):
        full = run("song", **song, **change)
        assert full["ended"] and full["endAt"] >= 240


def test_the_music_fades_in_when_a_song_starts_and_starts_over():
    assert FIELDS_BY_KEY["fade_in_seconds"].default == 3.0
    out = run("song", seconds=20, decode={}, fadeIn=3, restarts=[[8, 3], [12, None]], until=14)
    first, again, seek = out["volume"]
    for start in (first, again):  # from silence when the sound starts, to full 3 s later
        sound = start["sound"]
        assert start["plan"] == [["set", 0, pytest.approx(sound)],
                                 ["ramp", 1, pytest.approx(sound + 3)]]
    assert again["sound"] > first["sound"] + 7
    assert seek["plan"] == [["set", 1, pytest.approx(seek["sound"])]]  # full volume


def test_each_screen_declares_the_keys_it_answers():
    """A screen that sets `onKey` without declaring it stops with a ReferenceError (a module is
    strict): the TV's home screen showed no songs after the mini-player came."""
    src = (HERE.parent / "karaoke" / "static" / "app.js").read_text(encoding="utf-8")
    starts = [m.start() for m in re.finditer(r"^(?:async )?function \w+", src, re.M)] + [len(src)]
    declared = re.compile(r"\n  (?:let|const|var) onKey\b")
    undeclared = [re.match(r"(?:async )?function (\w+)", src[a:]).group(1)
                  for a, b in zip(starts, starts[1:], strict=False)
                  if re.search(r"\n  onKey = ", src[a:b]) and not declared.search(src[a:b])]
    assert undeclared == []


def test_tv_quick_play_uses_ready_selection_and_opens_the_remote_singer_picker():
    kinds = ["radio", "dj", "surprise", "shuffle"]
    songs = [{"id": "a", "status": "processing"}, {"id": "b", "status": "ready"}]
    assert run("quickPlay", kinds=[*kinds, "singers", "unknown"], songs=songs) == [
        *[[k, ["b"], ["b"]] for k in kinds], "singers"]
    assert run("quickPlay", kinds=["dj"], songs=[]) == ["No playable songs in this selection."]
