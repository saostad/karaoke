"""The shared discovery example also runs on Android in CarBrowseTest."""

import shutil
import subprocess
from pathlib import Path

import pytest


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
