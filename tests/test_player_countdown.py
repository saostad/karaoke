"""The player's line-timing helpers (karaoke/static/app.js), run with node."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

APP_JS = Path(__file__).resolve().parent.parent / "karaoke" / "static" / "app.js"

# Pulls the two pure functions out of app.js and runs them on the given lines/times.
RUNNER = r"""
const fs = require("fs");
// A Windows checkout may have CRLF line endings.
const src = fs.readFileSync(process.argv[1], "utf8").replace(/\r\n/g, "\n");
const grab = (name) => {
  const at = src.indexOf(`function ${name}(`);
  if (at < 0) throw new Error(`${name} not found in app.js`);
  return src.slice(at, src.indexOf("\n}\n", at) + 2);
};
const { breakCues, countdownAt, lineShowTimes, lineClearTimes } = new Function(
  `${grab("breakCues")}\n${grab("countdownAt")}\n${grab("lineShowTimes")}\n` +
  `${grab("lineClearTimes")}\n` +
  "return { breakCues, countdownAt, lineShowTimes, lineClearTimes };")();
const { lines, minGap, from, times, lead, clearGap, clearAfter } = JSON.parse(process.argv[2]);
const cues = minGap == null ? new Set() : breakCues(lines, minGap);
console.log(JSON.stringify({ cues: [...cues],
  at: times.map((t) => countdownAt(lines, cues, t, from)),
  show: lineShowTimes(lines, cues, lead),
  clear: lineClearTimes(lines, clearGap, clearAfter) }));  // JSON turns Infinity into null
"""


def run(lines, times, min_gap=6.0, count_from=3, lead=1.5, app_js=APP_JS, clear_gap=5.0,
        clear_after=2.0):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed: cannot run the player's JavaScript")
    arg = json.dumps({"lines": lines, "minGap": min_gap, "from": count_from, "times": times,
                      "lead": lead, "clearGap": clear_gap, "clearAfter": clear_after})
    out = subprocess.run([node, "-e", RUNNER, str(app_js), arg],
                         capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def line(start, end):
    return {"start": start, "end": end, "words": []}


LINES = [line(10.0, 14.0), line(15.0, 18.0), line(30.0, 33.0), line(35.0, 37.0)]


def test_only_long_breaks_and_the_intro_get_a_countdown():
    # intro 10 s, then a 1 s pause, a 12 s break, a 2 s pause
    assert run(LINES, [])["cues"] == [0, 2]
    assert run(LINES, [], min_gap=15.0)["cues"] == []


def test_reads_app_js_with_windows_line_endings(tmp_path):
    crlf = tmp_path / "app.js"
    crlf.write_bytes(APP_JS.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    assert run(LINES, [], app_js=crlf)["cues"] == [0, 2]


def test_counts_three_two_one_up_to_the_line():
    res = run(LINES, [6.9, 7.0, 7.5, 8.2, 9.5, 10.0, 26.5, 27.5, 28.5, 29.99, 30.5, 33.5])
    assert [a and a["n"] for a in res["at"]] == [
        None, 3, 3, 2, 1, None,  # intro, line at 10 s
        None, 3, 2, 1, None,  # break, line at 30 s
        None]  # the 2 s pause before the line at 35 s is too short
    assert res["at"][7]["line"] == 2


def test_short_break_counts_only_from_where_the_singing_stopped():
    lines = [line(0.0, 5.0), line(7.5, 9.0)]  # 2.5 s break with a countdown from 3
    res = run(lines, [5.0 - 0.1, 5.0, 6.0, 7.0], min_gap=2.0)
    assert [a and a["n"] for a in res["at"]] == [None, 3, 2, 1]


def test_a_line_is_not_cut_off_before_its_last_word_is_sung():
    lines = [line(10.0, 14.0),  # first line
             line(14.4, 17.0),  # starts 0.4 s after: switch when line 1 ends, at 14.0
             line(20.0, 22.0),  # 3 s gap: the usual 1.5 s early, at 18.5
             line(21.5, 23.0)]  # overlaps the line above: no later than its own start
    show = run(lines, [], min_gap=None)["show"]
    assert show == [8.5, 14.0, 18.5, 21.5]


def test_after_a_countdown_break_the_line_shows_when_it_starts():
    assert run(LINES, [])["show"][2] == 30.0  # the countdown is the lead-in


def test_a_sung_line_leaves_the_screen_when_a_break_follows():
    # a 1 s pause, a 12 s break, a 2 s pause, then the end of the song
    assert run(LINES, [])["clear"] == [None, 20.0, None, 39.0]
    assert run(LINES, [], clear_after=0.5)["clear"] == [None, 18.5, None, 37.5]


def test_short_pauses_keep_the_line():
    assert run(LINES, [], clear_gap=12.5)["clear"] == [None, None, None, 39.0]
    exactly = [line(0.0, 3.0), line(8.0, 9.0)]
    assert run(exactly, [])["clear"][0] == 5.0


def test_lines_are_never_cleared_when_turned_off_or_without_an_end_time():
    assert run(LINES, [], clear_gap=0)["clear"] == [None] * 4
    assert run([line(1.0, None), line(20.0, 22.0)], [])["clear"] == [None, 24.0]
