"""The shared discovery example also runs on Android in CarBrowseTest."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from karaoke.config import Settings


def test_car_home_drag_sections_cards_and_ordered_writes():
    if not (node := shutil.which("node")):
        pytest.skip("node is needed to run the Android Auto layout editor")
    default = next(f["default"] for f in Settings.schema() if f["key"] == "car_home_layout")
    script = """
import assert from "node:assert/strict";
import fs from "node:fs";
const source = fs.readFileSync("karaoke/static/car-layout.js", "utf8");
const moduleUrl = "data:text/javascript," + encodeURIComponent(source);
const { moveCarItem: move, layoutWriter } = await import(moduleUrl);
const start = JSON.parse(process.argv[1]);
const shifted = move(start, "action:shuffle:all", "action:radio");
assert(shifted.startsWith(
  "quick: action:shuffle:all action:radio action:dj action:surprise picks:"));
assert.equal(move(shifted, "action:shuffle:all", "action:surprise"), start);
const moved = move(shifted, "picks:", "quick:");
assert(moved.startsWith("picks: pick1 pick2 pick3 pick4 quick: action:shuffle:all"));
assert.equal(move(moved, "picks:", "quick:"), shifted);
const across = move(moved, "action:radio", "pick1");
assert(across.startsWith("picks: action:radio pick1"));
assert.deepEqual(across.split(" ").sort(), start.split(" ").sort());
assert.equal(move(start, "action:radio", "missing"), start);
const appended = move(start, "action:singers", "quick:");
assert(appended.includes("action:shuffle:all action:singers picks:"));
let finish;
const calls = [], states = [], errors = [];
const write = layoutWriter(value => {
  calls.push(value);
  if (calls.length === 1) return new Promise(resolve => { finish = resolve; });
  if (value === "bad") throw Error("offline");
}, state => states.push(state), error => errors.push(error.message));
const first = write(shifted);
write(moved);
write(across);
assert.deepEqual(calls, [shifted]);
finish();
await first;
assert.deepEqual(calls, [shifted, across]);
assert.deepEqual(states, ["Saving…", "Saved"]);
await write("bad");
assert.deepEqual(errors, ["offline"]);
assert.notEqual(states.at(-1), "Saved");
await write(start);
assert.equal(states.at(-1), "Saved");
"""
    subprocess.run([node, "--input-type=module", "-e", script, json.dumps(default)],
                   check=True, cwd=Path(__file__).resolve().parents[1])


def test_home_categories_and_daily_rotation():
    if not (node := shutil.which("node")):
        pytest.skip("node is needed to run the home page")
    script = """
import assert from 'node:assert/strict';
import fs from 'node:fs';
const source = fs.readFileSync("karaoke/static/home.js", "utf8");
const moduleUrl = "data:text/javascript," + encodeURIComponent(source);
const { homeRows, matchesType } = await import(moduleUrl);
const data = JSON.parse(fs.readFileSync("tests/home_rows.json"));
const playlists = data.playlists.map(p => ({...p, songs: p.songs.map(id => ({id}))}));
const opts = {...data, playlists, web: true};
const rows = homeRows(data.songs, opts);
const ids = row => row.songs.map(s => s.id).join("");
assert.deepEqual(rows.map(r => [r.key, r.title, ids(r)]), data.expected);
for (const r of rows.filter(r => r.type)) {
  assert.deepEqual(new Set(r.songs), new Set(data.songs.filter(s => matchesType(s, r.type))));
}
assert.deepEqual(homeRows([], opts), []);
assert.equal(ids(homeRows([...data.songs].reverse(), opts)[0]), ids(rows[0]));
assert.notEqual(ids(homeRows(data.songs, {...opts, day: data.day + 1})[0]), ids(rows[0]));
const tv = homeRows(data.songs, {...opts, allArtists: true, web: false});
assert.equal(tv.filter(r => r.key.startsWith("artist:")).length, 3);
assert.equal(tv.find(r => r.type === "video").title, "Music videos");
// A newest-first import grouped by artist, with almost all tracks eligible in all four rows.
const batch = Array.from({length: 400}, (_, i) => ({
  id: "song" + i, artist: "Artist " + Math.floor(i / 8), has_video: i === 0,
  duration: i % 8 ? 125 : 210,
}));
const shelves = (varietySeed, mixSeed) => homeRows(batch, {day: 100, varietySeed, mixSeed})
  .filter(r => ["audio", "short", "quick", "mix"].includes(r.key));
const first = shelves(77);
assert.deepEqual(first, shelves(77));
assert.equal(new Set(first.flatMap(r => r.songs.slice(0, 20).map(s => s.id))).size, 80);
assert.equal(new Set(first.flatMap(r => r.songs.slice(0, 5).map(s => s.artist))).size, 20);
first.forEach((r, i) => assert.notEqual(ids(r), ids(shelves(78)[i])));
assert.deepEqual(first.slice(0, 3), shelves(77, 42).slice(0, 3));
assert.notEqual(ids(first[3]), ids(shelves(77, 42)[3]));
const covers = data.songs.map((s, i) => ({...s, cover: i < 5}));
const privateArt = covers.map(({cover, ...s}) => ({...s, singer_picture: cover ? "local" : ""}));
assert.equal(ids(homeRows(covers, opts)[0]), ids(homeRows(privateArt, opts)[0]));
"""
    subprocess.run([node, "--input-type=module", "-e", script], check=True,
                   cwd=Path(__file__).resolve().parents[1])


def test_mixes_follow_the_mood_and_keep_singers_apart():
    if not (node := shutil.which("node")):
        pytest.skip("node is needed to run the home page")
    script = """
import assert from 'node:assert/strict';
import fs from 'node:fs';
const read = (f) => fs.readFileSync("karaoke/static/" + f, "utf8");
const load = (f) => import("data:text/javascript," + encodeURIComponent(read(f)));
const { djQueue, moodDistance, shuffleQueue, surpriseQueue } = await load("home.js");
const { nameFits } = await load("web.js");
const song = (i, more) =>
  ({ id: "s" + i, artist: "Singer " + i % 10, language: "fa", duration: 200, ...more });
const songs = Array.from({ length: 60 }, (_, i) => song(i));
const calm = { e: 15, b: 20, p: 10, h: 15, v: 60, t: 70, r: 10 };
const dance = { e: 80, b: 80, p: 70, h: 70, v: 60, t: 130, r: 80 };
const moods = Object.fromEntries(songs.map((s, i) => [s.id, i < 30 ? calm : dance]));
const ids = (list) => list.map((s) => s.id);
for (const at of [0, 30]) {  // the half that sounds like the seed plays first
  const queue = djQueue(songs[at], songs, { moods });
  assert.equal(new Set(ids(queue)).size, 59);
  assert(!ids(queue).includes(songs[at].id));
  assert(queue.slice(0, 20).every((s) => moods[s.id] === moods[songs[at].id]));
}
const apart = djQueue(songs[0], songs, { moods, random: () => 0 }).slice(0, 20);
apart.forEach((s, i) => i && assert.notEqual(s.artist, apart[i - 1].artist));
const sungLately = djQueue(songs[0], songs, { moods, recent: ["s1"], random: () => 0 });
assert(!ids(sungLately.slice(0, 20)).includes("s1"));
assert.equal(djQueue(songs[0], [songs[0]], {}).length, 0);
assert(moodDistance(song(1), song(2, { language: "en" })) > moodDistance(song(1), song(2)));
const halfTempo = { s0: { ...dance, t: 65 }, s1: dance };
assert(moodDistance(songs[0], songs[1], halfTempo) < 1e-9);
const mix = shuffleQueue(songs);
assert.deepEqual(ids(mix).sort(), ids(songs).sort());
assert.notDeepEqual(ids(mix), ids(songs));
assert.deepEqual(ids(surpriseQueue(songs, ["s1", "s2"]).slice(-2)).sort(), ["s1", "s2"]);
for (const typed of ["", "goo", "gogoosh", "googosh", "goofoosh", "ogogoosh", "googooshh",
  "گوگوش"]) assert(nameFits(typed, "Googoosh"), typed);
assert(nameFits("agili shad", "Shadmehr Aghili"));
for (const typed of ["moein", "gxxgoosh"]) assert(!nameFits(typed, "Googoosh"), typed);
"""
    subprocess.run([node, "--input-type=module", "-e", script], check=True,
                   cwd=Path(__file__).resolve().parents[1])
