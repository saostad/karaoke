"""The song's key (static/app.js KeyShifter): music moved up or down, its speed kept."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")


def run(semitones):
    out = subprocess.run(
        ["node", str(ROOT / "tests" / "key_sim.js"), str(ROOT / "karaoke" / "static" / "app.js"),
         json.dumps({"semitones": semitones})],
        capture_output=True, text=True, check=True, encoding="utf-8")
    return json.loads(out.stdout)


@pytest.mark.parametrize("semitones", [-6, -2, 1, 3, 6])
def test_the_music_moves_by_as_many_semitones_and_keeps_its_speed(semitones):
    got = run(semitones)
    assert abs(got["cents"]) <= 5  # in tune
    assert 0.45 <= got["level"] <= 0.55  # as loud
    assert len(got["gaps_ms"]) == 7 and all(abs(g - 500) <= 2 for g in got["gaps_ms"])  # as fast
    assert abs(got["begins"] - got["latency"]) <= 0.012  # as late as it says (the voice waits so)
    assert got["latency"] < 0.1


@pytest.mark.parametrize("semitones", [-3, 2])
def test_left_and_right_stay_together(semitones):
    assert run(semitones)["together"] > 0.9  # heard on one speaker: no part cancels out


def test_a_song_moves_at_most_six_semitones():
    assert run(0)["most"] == 6
