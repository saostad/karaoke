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


# ---------- gliding to the next line ----------------------------------------------------

MOVES = r"""
const src = require("fs").readFileSync(process.argv[1], "utf8").replace(/\r\n/g, "\n");
const at = src.indexOf("function lineMoves(");
const f = new Function(`${src.slice(at, src.indexOf("\n}\n", at) + 2)}; return lineMoves;`)();
console.log(JSON.stringify(f(...JSON.parse(process.argv[2]))));
"""


def moves(before, after):
    """Rows as (key, y, size, light)."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed: cannot run the player's JavaScript")
    arg = json.dumps([{k: {"y": y, "size": size, "light": light} for k, y, size, light in rows}
                      for rows in (before, after)])
    out = subprocess.run([node, "-e", MOVES, str(APP_JS), arg], capture_output=True, text=True,
                         check=True)
    got = json.loads(out.stdout)
    return got["up"], got["out"]


BEFORE = [("3", 100, 50, 0.4), ("4", 200, 100, 1), ("5", 300, 60, 0.4), ("6", 400, 60, 0.2)]
AFTER = [("4", 100, 50, 0.4), ("5", 200, 100, 1), ("6", 300, 60, 0.4), ("7", 400, 60, 0.2)]


def test_every_line_starts_where_it_was_and_the_first_one_leaves_upwards():
    up, out = moves(BEFORE, AFTER)
    assert up["5"] == {"dy": 100, "scale": 0.6, "light": 0.4}  # grows into the big place
    assert up["4"] == {"dy": 100, "scale": 2, "light": 1}  # shrinks
    assert up["7"] == {"dy": 100, "scale": 1, "light": 0}  # comes from below
    assert out == {"3": {"dy": -100}}
    up, out = moves(AFTER, BEFORE)  # back in the song: the other way
    assert up["3"] == {"dy": -100, "scale": 1, "light": 0} and out == {"7": {"dy": 100}}


def test_nothing_moves_while_the_countdown_counts():
    rows = [("0", 100, 50, 0), ("cd", 200, 128, 1), ("1", 320, 60, 0.4)]
    up, out = moves(rows, rows)
    assert out == {} and all(m["dy"] == 0 and m["scale"] == 1 for m in up.values())
    assert up["cd"]["light"] == up["1"]["light"] == 1


def test_a_jump_in_the_song_only_fades_and_a_line_that_is_gone_stays_gone():
    up, out = moves(BEFORE, [("20", 200, 100, 1), ("21", 300, 60, 0.4)])
    assert out == {} and up["20"] == {"dy": 0, "scale": 1, "light": 0}
    gone = [("3", 100, 50, 0), *BEFORE[1:]]
    assert moves(gone, AFTER)[1] == {}


def test_the_song_sung_last_is_first_in_the_list():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed: cannot run the page's JavaScript")
    src = APP_JS.read_text(encoding="utf-8")
    at = src.index("function lastFirst(")
    code = src[at:src.index("\n}\n", at) + 3] + """
const songs = ["a", "b", "c"].map((id) => ({ id }));
const ids = (last) => lastFirst(songs, last).map((s) => s.id).join("");
console.log(JSON.stringify([ids("c"), ids(null), ids("deleted"), songs.length]));"""
    out = subprocess.run([node, "-e", code], capture_output=True, text=True, check=True)
    assert json.loads(out.stdout) == ["cab", "abc", "abc", 3]
