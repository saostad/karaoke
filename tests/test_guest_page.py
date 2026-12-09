"""The guests' "Add a song" page (karaoke/static/app.js): its messages and queue, with node."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

APP_JS = Path(__file__).resolve().parent.parent / "karaoke" / "static" / "app.js"

RUNNER = r"""
const src = require("fs").readFileSync(process.argv[1], "utf8").replace(/\r\n/g, "\n");
const grab = (name) => {
  const at = src.indexOf(`function ${name}(`);
  if (at < 0) throw new Error(`${name} not found in app.js`);
  return src.slice(at, src.indexOf("\n}\n", at) + 3);
};
const [name, args] = [process.argv[2], JSON.parse(process.argv[3])];
console.log(JSON.stringify(new Function(`${grab(name)}; return ${name};`)()(...args)));
"""


def run(name, *args):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed: cannot run the page's JavaScript")
    out = subprocess.run([node, "-e", RUNNER, str(APP_JS), name, json.dumps(args)],
                         capture_output=True, text=True, encoding="utf-8", check=True)
    return json.loads(out.stdout)


def test_guest_is_told_what_happened_to_every_song_in_the_link():
    got = run("addedMessages", {
        "playlist": None, "warnings": [],
        "songs": [{"title": "New", "status": "queued"},
                  {"title": "Old", "status": "ready", "already_added": True},
                  {"title": "Waiting", "status": "queued", "already_added": True},
                  {"title": "Broken", "status": "queued", "already_added": True, "retried": True}],
        "failed": [{"url": "x", "error": "Mix: longer than the 15 min limit"}]})
    assert got == [
        {"kind": "ok", "text": "Added “New”."},
        {"kind": "ok", "text": "“Old” is already here, ready to sing."},
        {"kind": "", "text": "“Waiting” was already added."},
        {"kind": "ok", "text": "“Broken” failed before. Trying it again."},
        {"kind": "err", "text": "Mix: longer than the 15 min limit"}]


def test_queue_is_in_working_order_and_only_own_songs_are_listed_after_it():
    def song(sid, status, updated):
        return {"id": sid, "status": status, "updated_at": updated}

    got = run("guestList", [song("third", "queued", 30), song("second", "queued", 20),
                            song("now", "processing", 40), song("mine", "ready", 5),
                            song("bad", "error", 6), song("theirs", "ready", 7)],
              ["mine", "bad", "third"])
    assert [s["id"] for s in got["queue"]] == ["now", "second", "third"]
    assert [s["id"] for s in got["done"]] == ["mine", "bad"]
