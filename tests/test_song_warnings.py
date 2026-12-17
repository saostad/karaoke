"""A song in the Songs list (karaoke/static/app.js), run with node: its picture, and its warnings
behind an icon."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

APP_JS = Path(__file__).resolve().parent.parent / "karaoke" / "static" / "app.js"

# Runs the real songRow with the helpers it uses, for one song.
RUNNER = r"""
const src = require("fs").readFileSync(process.argv[1], "utf8").replace(/\r\n/g, "\n");
const grab = (start, end) => {
  const at = src.indexOf(start);
  if (at < 0) throw new Error(`${start} not found in app.js`);
  return src.slice(at, src.indexOf(end, at) + end.length);
};
const { song, open, artist, web } = JSON.parse(process.argv[2]);
const songRow = new Function("WEB", [
  grab("const esc =", ");\n"), grab("const fmt =", "\n};\n"), grab("const STEP_LABEL", "};\n"),
  grab("const ICON =", "\n};\n"), grab("const icon =", ";\n"), grab("const warnCount", ";\n"),
  grab("const foundLine", ";\n"), grab("function artHue(", "\n}\n"),
  grab("function artStyle(", "\n}\n"), grab("const artImg", ";\n"), grab("const songPic", ";\n"),
  grab("const AGO =", ";\n"), grab("function whenAgo(", "\n}\n"),
  grab("function playsText(", "\n}\n"),
  "const BIG_SCREEN = false, TV_BUTTONS = !WEB;", grab("function songRow(", "\n}\n"),
  "return songRow;"].join("\n"))(web);
console.log(songRow(song, open, false, null, artist));
"""


def row(notices, warnings_open=False, *, artist=False, web=False):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed: cannot run the page's JavaScript")
    song = {"id": "abc", "title": "Song", "artist": "Singer", "duration": 60, "status": "ready",
            "has_video": False, "error": None, "source_url": None, "notices": notices}
    args = {"song": song, "open": warnings_open, "artist": artist, "web": web}
    out = subprocess.run([node, "-e", RUNNER, str(APP_JS), json.dumps(args)],
                         capture_output=True, text=True, encoding="utf-8", check=True)
    return out.stdout


def test_the_songs_picture_comes_before_its_name():
    html = row([])
    assert 0 < html.index('src="/media/abc/thumb.jpg"') < html.index(">Song<")


def test_no_icon_without_warnings():
    assert 'data-act="warnings"' not in row([])


def test_warnings_are_closed_until_the_icon_is_pressed():
    html = row(["2 lines <unclear>", "Slow model used"])
    assert 'data-act="warnings" aria-expanded="false" aria-label="2 warnings' in html
    assert '<div class="warnings" hidden>' in html
    assert "2 lines &lt;unclear&gt;" in html and "Slow model used" in html


def test_opened_warnings_stay_open_when_the_list_is_redrawn():
    html = row(["2 lines unclear"], warnings_open=True)
    assert 'aria-expanded="true" aria-label="1 warning about' in html
    assert 'class="warnings"' in html and 'class="warnings" hidden' not in html


def test_artist_tracks_have_separate_play_and_warning_targets_and_a_menu():
    html = row(["Review <timing>"], warnings_open=True, artist=True)
    assert 'href="#/play/abc"' in html and 'class="song-pic"' not in html
    assert html.index("</a>") < html.index('data-act="warnings"')
    assert 'aria-expanded="true"' in html and "Review &lt;timing&gt;" in html
    assert 'data-act="more"' in html and 'data-act="playlist"' in html
    assert 'data-act="delete"' not in html
    assert 'data-act="tv"' in html
    assert 'data-act="tv"' not in row([], artist=True, web=True)
