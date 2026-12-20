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
const { kept, listed, stored, after, preview, tv, step, playlist, synced } =
  JSON.parse(process.argv[2]);
const session = new Map(stored === undefined ? [] : [["playOrder", stored]]), asked = [];
const sessionGet = (k) => session.get(k) ?? null, sessionSet = (k, v) => session.set(k, v);
const api = async (path) => {
  asked.push(path);
  if (path === "/api/songs") return { songs: listed };
  const id = path.split("/").pop();
  if (id === "deleted") throw Object.assign(new Error("gone"), {status: 404});
  return listed.find(s => s.id === id) || { id, status: "ready" };
};
console.warn = () => {};
const [keepPlayOrder, songAfter, upcomingSongs] = new Function(
  "sessionGet", "sessionSet", "api", "TV", "playlistsSync", [
  grab("let orderRevision =", "// The song that was opened last"),
  "return [keepPlayOrder, songAfter, upcomingSongs];"].join("\n"))(sessionGet, sessionSet, api, tv,
  async () => synced ? [{id: playlist, songs: synced.map(id => ({id}))}] : []);
if (kept) keepPlayOrder(kept.map((id) => ({ id })), playlist);
if (preview) upcomingSongs(after).then(songs =>
  console.log(JSON.stringify({ids: songs.map(s => s.id), asked})));
else songAfter(after, step).then((next) =>
  console.log(JSON.stringify({ next: next && next.id, asked })));
"""


def after(song, kept=None, listed=(), stored=None, preview=False, **options):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed: cannot run the page's JavaScript")
    data = {**options, "preview": preview, "kept": kept, "after": song,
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
    assert got == {"next": "z", "asked": ["/api/songs"]}
    assert after("q", stored="{not json", listed=[("q", "ready"), ("r", "ready")])["next"] == "r"


def test_nothing_when_it_is_the_only_song():
    assert after("a", kept=["a"])["next"] is None


def test_queue_follows_the_saved_shuffle_and_wraps_without_repeating_the_current_song():
    kept = ["b", "e", "a", "d"]
    listed = [(i, "ready") for i in "abcde"]
    assert after("e", kept, listed, preview=True) == {
        "ids": ["a", "d", "b"], "asked": ["/api/songs"]}
    assert after("a", ["a"], listed, preview=True)["ids"] == []


def test_queue_and_autoplay_skip_deleted_and_unready_songs():
    listed = [("a", "ready"), ("b", "processing"), ("c", "ready"), ("d", "ready")]
    for kept in (["d", "a", "deleted", "b", "c"], ["d", "a", "b", "c"], None):
        queue = after("a", kept, listed, preview=True)["ids"]
        assert queue == ["c", "d"]
        assert after("a", kept, listed)["next"] == queue[0]


def test_tv_single_song_shelf_and_stale_orders_continue_through_ready_library():
    listed = [("a", "ready"), ("b", "ready"), ("c", "processing"), ("d", "ready")]
    for kept in (["b"], ["b", "deleted", "c"], None):
        assert after("b", kept, listed, tv=True, preview=True)["ids"] == ["d", "a"]
        assert after("b", kept, listed, tv=True)["next"] == "d"
        assert after("b", kept, listed, tv=True, step=-1)["next"] == "a"
    assert after("b", ["b"], [("b", "ready")], tv=True)["next"] is None


def test_tv_playlist_updates_and_shuffle_wrap_in_both_directions():
    listed = [(i, "ready") for i in "abcd"]
    for options, expected in [
        ({}, ["d", "a"]),
        ({"playlist": "party", "synced": ["b", "a", "deleted", "c"]}, ["a", "c"]),
        ({"playlist": "party", "synced": ["a", "c"]}, ["c", "a"]),
        ({"playlist": "party", "synced": ["b"]}, []),
    ]:
        args = dict(kept=["a", "b", "d"], listed=listed, tv=True, **options)
        assert after("b", preview=True, **args)["ids"] == expected
        assert after("b", **args)["next"] == (expected[0] if expected else None)
        assert after("b", step=-1, **args)["next"] == (expected[-1] if expected else None)


def test_a_list_on_the_page_is_the_play_order_only_once_a_song_is_picked_from_it():
    if not (node := shutil.which("node")):
        pytest.skip("node is needed to run app.js")
    script = """
const src = require("fs").readFileSync(process.argv[1], "utf8").replace(/\\r\\n/g, "\\n");
const at = src.indexOf("let orderRevision =");
const part = src.slice(at, src.indexOf("function savedOrder", at)) +
  "return [keepPlayOrder, keepListOrder, playFromList];";
const run = (activePlayer, TV = false) => {
  const session = {};
  const [keepPlayOrder, keepListOrder, playFromList] = new Function(
    "sessionGet", "sessionSet", "TV", "activePlayer", part)(
    (k) => session[k] ?? null, (k, v) => { session[k] = v; }, TV, activePlayer);
  keepPlayOrder([{id: "mix"}]);
  keepListOrder([{id: "a"}, {id: "b"}], "party");
  const before = session.playOrder;
  playFromList();
  return [before, session.playOrder, session.playPlaylist];
};
console.log(JSON.stringify([run({}), run(null), run({}, true)]));
"""
    out = subprocess.run([node, "-e", script, str(APP_JS)], capture_output=True, text=True,
                         check=True, encoding="utf-8")
    picked = ['["a","b"]', "party"]
    assert json.loads(out.stdout) == [['["mix"]', *picked], ['["a","b"]', *picked],
                                      ['["a","b"]', *picked]]


def test_the_page_pausing_and_playing_its_own_sound_is_not_taken_for_the_phones_buttons():
    """An <audio>'s events come later: a pause and play at once by the page (a song after
    another) looked like the lock screen's buttons, and the player went on answering itself."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed: cannot run the page's JavaScript")
    runner = r"""
const src = require("fs").readFileSync(process.argv[1], "utf8").replace(/\r\n/g, "\n");
const at = src.indexOf("class WebAudioBridge");
const end = src.indexOf("\nfunction getWebAudioBridge", at);
const part = src.slice(at, end) + "\nreturn WebAudioBridge;";
const on = {}, el = { paused: true, style: {}, addEventListener: (e, f) => { on[e] = f; },
  play: async () => { if (el.paused) { el.paused = false; queueMicrotask(() => on.play()); } },
  pause: () => { if (!el.paused) { el.paused = true; queueMicrotask(() => on.pause()); } } };
const Ctx = class { state = "running"; createGain() { return { connect() {} }; }
  createMediaStreamDestination() { return { stream: {} }; } };
const Bridge = new Function("window", "navigator", "document", part)(
  { AudioContext: Ctx }, { userAgent: "", platform: "" },
  { createElement: () => el, body: { appendChild() {} } });
const asked = [], bridge = new Bridge();
bridge.onExternalPause = () => asked.push("pause");
bridge.onExternalPlay = () => asked.push("play");
const later = () => new Promise((r) => setImmediate(r));
(async () => {
  await bridge.ensurePlaying(); await later();
  bridge.pause(); await bridge.ensurePlaying(); await later();
  const own = [...asked];
  el.pause(); await later(); el.play(); await later();  // the lock screen's
  console.log(JSON.stringify([own, asked]));
})();
"""
    out = subprocess.run([node, "-e", runner, str(APP_JS)], capture_output=True, text=True,
                         encoding="utf-8", check=True)
    assert json.loads(out.stdout) == [[], ["pause", "play"]]
