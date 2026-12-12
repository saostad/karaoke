"""Autoplay (karaoke/static/app.js, run with node): which song plays when one ends."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

APP_JS = Path(__file__).resolve().parent.parent / "karaoke" / "static" / "app.js"

# The real keepPlayOrder and songAfter, with the session storage and the server faked.
RUNNER = r"""
const src = require("fs").readFileSync(process.argv[1], "utf8").replace(/\r\n/g, "\n");
const grab = (start, end) => {
  const at = src.indexOf(start);
  if (at < 0) throw new Error(`${start} not found in app.js`);
  return src.slice(at, src.indexOf(end, at) + end.length);
};
const { kept, listed, stored, after } = JSON.parse(process.argv[2]);
const session = new Map(stored === undefined ? [] : [["playOrder", stored]]), asked = [];
const sessionGet = (k) => session.get(k) ?? null, sessionSet = (k, v) => session.set(k, v);
const api = async (path) => {
  asked.push(path);
  return path === "/api/songs" ? { songs: listed } : { id: path.split("/").pop() };
};
console.warn = () => {};
const [keepPlayOrder, songAfter] = new Function("sessionGet", "sessionSet", "api", [
  grab("function keepPlayOrder(", "\n"), grab("async function songAfter(", "\n}\n"),
  "return [keepPlayOrder, songAfter];"].join("\n"))(sessionGet, sessionSet, api);
if (kept) keepPlayOrder(kept.map((id) => ({ id })));
songAfter(after).then((next) => console.log(JSON.stringify({ next: next && next.id, asked })));
"""


def after(song, kept=None, listed=(), stored=None):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed: cannot run the page's JavaScript")
    data = {"kept": kept, "after": song,
            "listed": [{"id": i, "status": st} for i, st in listed]}
    if stored is not None:
        data["stored"] = stored
    out = subprocess.run([node, "-e", RUNNER, str(APP_JS), json.dumps(data)],
                         capture_output=True, text=True, encoding="utf-8", check=True)
    return json.loads(out.stdout)


def test_the_next_one_down_in_the_list_it_was_picked_from():
    assert after("b", kept=["a", "b", "c"]) == {"next": "c", "asked": ["/api/songs/c"]}


def test_after_the_last_the_first():
    assert after("c", kept=["a", "b", "c"])["next"] == "a"


def test_from_elsewhere_all_the_ready_songs():
    got = after("x", kept=["a", "b"], listed=[("x", "ready"), ("y", "processing"), ("z", "ready")])
    assert got == {"next": "z", "asked": ["/api/songs", "/api/songs/z"]}
    assert after("q", stored="{not json", listed=[("q", "ready"), ("r", "ready")])["next"] == "r"


def test_nothing_when_it_is_the_only_song():
    assert after("a", kept=["a"])["next"] is None
