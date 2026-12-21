"""SQLite storage: songs, durable per-step state, and versioned lyrics with provenance."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS songs (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    artist TEXT,
    source_path TEXT NOT NULL UNIQUE,
    source_url TEXT,                         -- set when added from a link (YouTube...)
    lyrics_path TEXT,
    has_video INTEGER NOT NULL DEFAULT 0,
    duration REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'queued',   -- queued | processing | ready | error | new
    error TEXT,
    offset_ms INTEGER NOT NULL DEFAULT 0,
    lyrics_version INTEGER NOT NULL DEFAULT 0,
    notices TEXT NOT NULL DEFAULT '[]',      -- JSON list of fallback/degraded-path notices
    background TEXT,                         -- behind the lyrics; NULL: the one for all songs
    language TEXT,                           -- sung in (language.LANGUAGES); NULL: not known yet
    language_source TEXT,                    -- ai | human | agent | setting | lyrics
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS steps (
    song_id TEXT NOT NULL REFERENCES songs(id) ON DELETE CASCADE,
    name TEXT NOT NULL,                      -- one of STEP_NAMES
    status TEXT NOT NULL,                    -- pending | running | done | skipped | error
    started_at REAL,
    finished_at REAL,
    error TEXT,
    detail TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (song_id, name)
);
CREATE TABLE IF NOT EXISTS lyrics (
    song_id TEXT NOT NULL REFERENCES songs(id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    data TEXT NOT NULL,
    source TEXT NOT NULL,                    -- whisper | reference | aligner | human | agent | file
    model TEXT,                              -- AI model; for reference: where its words are from
    note TEXT,
    created_at REAL NOT NULL,
    PRIMARY KEY (song_id, version)
);
-- The song's real lyrics, which the heard words are checked against (correct.py, lookup.py).
CREATE TABLE IF NOT EXISTS reference_lyrics (
    song_id TEXT NOT NULL REFERENCES songs(id) ON DELETE CASCADE,
    provider TEXT NOT NULL,                  -- lrclib | web | video (description) | human | agent
    text TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    artist TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    model TEXT,                              -- the AI model, when an agent supplied them
    score REAL,                              -- 0..1 match with the heard words; NULL: not compared
    used INTEGER NOT NULL DEFAULT 0,         -- the current words were fixed with this one
    created_at REAL NOT NULL,
    PRIMARY KEY (song_id, provider)
);
-- Videos made of a song to play without Karaoke (export.py), and those waiting to be made.
CREATE TABLE IF NOT EXISTS exports (
    id TEXT PRIMARY KEY,
    song_id TEXT NOT NULL REFERENCES songs(id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT 'queued',   -- queued | running | done | error
    progress REAL NOT NULL DEFAULT 0,        -- 0..1
    singer REAL NOT NULL,                    -- how loud the singer is, 0..1
    offset_ms INTEGER NOT NULL,
    lyrics_version INTEGER NOT NULL,
    background TEXT,                         -- behind the lyrics; NULL (old rows): the original
    brightness REAL,                         -- ... and its brightness, 0..1; NULL: the setting
    path TEXT,                               -- the video, when done
    size INTEGER,                            -- bytes
    error TEXT,
    created_at REAL NOT NULL
);
-- The user's playlists, the same on every device that uses this server (the web player's are
-- kept in each browser). A deleted one stays as deleted, so a device that was away doesn't
-- bring it back.
CREATE TABLE IF NOT EXISTS playlists (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    songs TEXT NOT NULL DEFAULT '[]',        -- JSON: [{id, title, artist}], in playing order
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    deleted INTEGER NOT NULL DEFAULT 0
);
-- The user's own pictures and looping videos to show behind the lyrics.
CREATE TABLE IF NOT EXISTS backgrounds (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,                      -- picture (JPEG) | loop (silent MP4)
    created_at REAL NOT NULL
);
-- What the radio's presenter says (radio.py): a file in data_dir/radio, and who spoke it.
CREATE TABLE IF NOT EXISTS bulletins (
    start INTEGER PRIMARY KEY, expires INTEGER NOT NULL, state TEXT NOT NULL,
    checked INTEGER NOT NULL, clip TEXT, detail TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS listener_reviewer (
    id INTEGER PRIMARY KEY CHECK (id=1), digest TEXT NOT NULL, expires INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS listener_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT, origin TEXT UNIQUE NOT NULL,
    received INTEGER NOT NULL, status TEXT NOT NULL, duration REAL NOT NULL,
    approved INTEGER, clip TEXT, model TEXT, intro TEXT
);
CREATE TABLE IF NOT EXISTS radio_inbox (
    source TEXT PRIMARY KEY, cursor INTEGER NOT NULL, username TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS radio_clips (
    name TEXT PRIMARY KEY,
    language TEXT NOT NULL,                  -- fa | en
    text TEXT NOT NULL,
    voice TEXT NOT NULL,
    model TEXT NOT NULL,                     -- the text-to-speech model
    made_at REAL NOT NULL
);
-- A picture of each singer (singers.py), by service.singer_key. picture: a file in
-- data_dir/singers, NULL = none (found_at says when it was looked for). source: wikipedia |
-- deezer | own (chosen by the user). free: anyone may share it, so the web player gets it.
-- refused: "Not this singer"; it isn't looked up again.
CREATE TABLE IF NOT EXISTS singers (
    key TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    picture TEXT,
    source TEXT,
    page TEXT,
    free INTEGER NOT NULL DEFAULT 0,
    refused INTEGER NOT NULL DEFAULT 0,
    found_at REAL NOT NULL
);
-- Each time a song was sung on a screen of this server: played for 30 seconds, or to its end
-- (app.js, viewPlayer). device: tv | phone | computer | browser.
CREATE TABLE IF NOT EXISTS plays (
    song_id TEXT NOT NULL REFERENCES songs(id) ON DELETE CASCADE,
    at REAL NOT NULL,
    device TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS plays_song ON plays(song_id);
"""

STEP_NAMES = ("download", "extract", "separate", "transcribe", "correct", "align")


class DB:
    def __init__(self, path: Path):
        self.path = path
        self._local = threading.local()
        self._write_lock = threading.Lock()
        with self.conn() as c:
            c.executescript(SCHEMA)
            self._migrate(c)

    @staticmethod
    def _migrate(c: sqlite3.Connection) -> None:
        cols = {r["name"] for r in c.execute("PRAGMA table_info(songs)")}
        if "source_url" not in cols:
            c.execute("ALTER TABLE songs ADD COLUMN source_url TEXT")
        if "background" not in cols:
            c.execute("ALTER TABLE songs ADD COLUMN background TEXT")
        if "language" not in cols:
            c.execute("ALTER TABLE songs ADD COLUMN language TEXT")
            c.execute("ALTER TABLE songs ADD COLUMN language_source TEXT")
            # Until then, every song was taken for Persian.
            c.execute("UPDATE songs SET language='fa', language_source='setting'"
                      " WHERE lyrics_version > 0")
        if "background" not in {r["name"] for r in c.execute("PRAGMA table_info(exports)")}:
            c.execute("ALTER TABLE exports ADD COLUMN background TEXT")
            c.execute("ALTER TABLE exports ADD COLUMN brightness REAL")
        # Animations of earlier versions: the one that shows instead (visuals.RESTYLED).
        for old, new in (("waves", "aurora"), ("bars", "glow"), ("ring", "pulse")):
            c.execute("UPDATE songs SET background=? WHERE background=?", (new, old))
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS songs_source_url ON songs(source_url)"
                  " WHERE source_url IS NOT NULL")
        # Songs from before the download step existed came from files.
        c.execute("INSERT OR IGNORE INTO steps (song_id, name, status)"
                  " SELECT id, 'download', 'skipped' FROM songs")
        # ... and from before the words were checked: not done unless asked for.
        c.execute("INSERT OR IGNORE INTO steps (song_id, name, status)"
                  " SELECT id, 'correct', 'skipped' FROM songs")

    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(self.path, timeout=30)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA foreign_keys = ON")
            c.execute("PRAGMA journal_mode = WAL")
            self._local.conn = c
        return c

    def write(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        with self._write_lock:
            c = self.conn()
            cur = c.execute(sql, params)
            c.commit()
            return cur

    # songs ---------------------------------------------------------------------------
    def add_song(self, song_id: str, title: str, artist: str | None, source_path: str,
                 lyrics_path: str | None, has_video: bool, duration: float, status: str,
                 source_url: str | None = None) -> None:
        now = time.time()
        self.write(
            "INSERT INTO songs (id, title, artist, source_path, source_url, lyrics_path,"
            " has_video, duration, status, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (song_id, title, artist, source_path, source_url, lyrics_path, int(has_video),
             duration, status, now, now),
        )
        for name in STEP_NAMES:
            first = "pending" if source_url or name != "download" else "skipped"
            self.write("INSERT INTO steps (song_id, name, status) VALUES (?,?,?)",
                       (song_id, name, first))

    def song(self, song_id: str) -> dict[str, Any] | None:
        row = self.conn().execute("SELECT * FROM songs WHERE id=?", (song_id,)).fetchone()
        return _song(row) if row else None

    def song_by_source(self, source_path: str) -> dict[str, Any] | None:
        row = self.conn().execute("SELECT * FROM songs WHERE source_path=?",
                                  (source_path,)).fetchone()
        return _song(row) if row else None

    def song_by_url(self, url: str) -> dict[str, Any] | None:
        row = self.conn().execute("SELECT * FROM songs WHERE source_url=?", (url,)).fetchone()
        return _song(row) if row else None

    def songs(self) -> list[dict[str, Any]]:
        rows = self.conn().execute("SELECT * FROM songs ORDER BY created_at DESC").fetchall()
        return [_song(r) for r in rows]

    def update_song(self, song_id: str, **fields: Any) -> None:
        if "notices" in fields:
            fields["notices"] = json.dumps(fields["notices"], ensure_ascii=False)
        fields["updated_at"] = time.time()
        cols = ", ".join(f"{k}=?" for k in fields)
        self.write(f"UPDATE songs SET {cols} WHERE id=?", (*fields.values(), song_id))

    def delete_song(self, song_id: str) -> None:
        self.write("DELETE FROM songs WHERE id=?", (song_id,))

    def add_play(self, song_id: str, device: str, at: float | None = None) -> None:
        self.write("INSERT INTO plays (song_id, at, device) VALUES (?, ?, ?)",
                   (song_id, time.time() if at is None else at, device))

    def plays(self) -> dict[str, tuple[int, float]]:
        """Each played song's number of plays and when it was last played."""
        rows = self.conn().execute(
            "SELECT song_id, COUNT(*) AS n, MAX(at) AS last FROM plays GROUP BY song_id")
        return {r["song_id"]: (r["n"], r["last"]) for r in rows}

    def plays_since(self) -> float | None:
        """When the first play was counted."""
        return self.conn().execute("SELECT MIN(at) FROM plays").fetchone()[0]

    # steps ---------------------------------------------------------------------------
    def steps(self, song_id: str) -> list[dict[str, Any]]:
        rows = self.conn().execute("SELECT * FROM steps WHERE song_id=?", (song_id,)).fetchall()
        order = {n: i for i, n in enumerate(STEP_NAMES)}
        out = [dict(r) | {"detail": json.loads(r["detail"])} for r in rows]
        return sorted(out, key=lambda s: order.get(s["name"], 99))

    def set_step(self, song_id: str, name: str, status: str, error: str | None = None,
                 detail: dict[str, Any] | None = None) -> None:
        now = time.time()
        sets = ["status=?", "error=?"]
        params: list[Any] = [status, error]
        if status == "running":
            sets += ["started_at=?", "finished_at=NULL"]
            params.append(now)
        elif status in ("done", "skipped", "error"):
            sets.append("finished_at=?")
            params.append(now)
        elif status == "pending":
            sets += ["started_at=NULL", "finished_at=NULL"]
        if detail is not None:
            sets.append("detail=?")
            params.append(json.dumps(detail, ensure_ascii=False))
        self.write(f"UPDATE steps SET {', '.join(sets)} WHERE song_id=? AND name=?",
                   (*params, song_id, name))

    # lyrics --------------------------------------------------------------------------
    def save_lyrics(self, song_id: str, data: dict[str, Any], source: str, model: str | None,
                    note: str | None, expected_version: int | None) -> int:
        """Insert a new lyrics version. Raises VersionConflict if expected_version is stale."""
        with self._write_lock:
            c = self.conn()
            row = c.execute("SELECT lyrics_version FROM songs WHERE id=?", (song_id,)).fetchone()
            if row is None:
                raise KeyError(song_id)
            current = row["lyrics_version"]
            if expected_version is not None and expected_version != current:
                raise VersionConflict(current)
            new = current + 1
            c.execute(
                "INSERT INTO lyrics (song_id, version, data, source, model, note, created_at)"
                " VALUES (?,?,?,?,?,?,?)",
                (song_id, new, json.dumps(data, ensure_ascii=False), source, model, note,
                 time.time()),
            )
            c.execute("UPDATE songs SET lyrics_version=?, updated_at=? WHERE id=?",
                      (new, time.time(), song_id))
            c.commit()
            return new

    def lyrics(self, song_id: str, version: int | None = None) -> dict[str, Any] | None:
        if version is None:
            row = self.conn().execute(
                "SELECT * FROM lyrics WHERE song_id=? ORDER BY version DESC LIMIT 1", (song_id,)
            ).fetchone()
        else:
            row = self.conn().execute("SELECT * FROM lyrics WHERE song_id=? AND version=?",
                                      (song_id, version)).fetchone()
        return dict(row) | {"data": json.loads(row["data"])} if row else None

    def lyrics_history(self, song_id: str) -> list[dict[str, Any]]:
        rows = self.conn().execute(
            "SELECT version, source, model, note, created_at FROM lyrics WHERE song_id=?"
            " ORDER BY version DESC", (song_id,)).fetchall()
        return [dict(r) for r in rows]


    # reference lyrics ----------------------------------------------------------------
    def save_reference(self, song_id: str, provider: str, text: str, title: str = "",
                       artist: str = "", url: str = "", model: str | None = None) -> None:
        self.write("INSERT OR REPLACE INTO reference_lyrics (song_id, provider, text, title,"
                   " artist, url, model, created_at) VALUES (?,?,?,?,?,?,?,?)",
                   (song_id, provider, text, title, artist, url, model, time.time()))

    def use_reference(self, song_id: str, provider: str | None, score: float | None) -> None:
        """Mark the reference the current words were fixed with (None: not fixed)."""
        self.write("UPDATE reference_lyrics SET used=(provider IS ?),"
                   " score=CASE WHEN provider IS ? THEN ? ELSE score END WHERE song_id=?",
                   (provider, provider, score, song_id))

    def references(self, song_id: str) -> list[dict[str, Any]]:
        rows = self.conn().execute("SELECT * FROM reference_lyrics WHERE song_id=?"
                                   " ORDER BY created_at DESC", (song_id,)).fetchall()
        return [dict(r) | {"used": bool(r["used"])} for r in rows]

    def delete_references(self, song_id: str, providers: tuple[str, ...]) -> None:
        marks = ",".join("?" * len(providers))
        self.write(f"DELETE FROM reference_lyrics WHERE song_id=? AND provider IN ({marks})",
                   (song_id, *providers))


    # exports -------------------------------------------------------------------------
    def add_export(self, export_id: str, song_id: str, singer: float, offset_ms: int,
                   lyrics_version: int, background: str, brightness: float) -> None:
        self.write("INSERT INTO exports (id, song_id, singer, offset_ms, lyrics_version,"
                   " background, brightness, created_at) VALUES (?,?,?,?,?,?,?,?)",
                   (export_id, song_id, singer, offset_ms, lyrics_version, background,
                    brightness, time.time()))

    def export(self, export_id: str) -> dict[str, Any] | None:
        row = self.conn().execute("SELECT * FROM exports WHERE id=?", (export_id,)).fetchone()
        return dict(row) if row else None

    def exports(self, song_id: str) -> list[dict[str, Any]]:
        rows = self.conn().execute("SELECT * FROM exports WHERE song_id=?"
                                   " ORDER BY created_at DESC", (song_id,)).fetchall()
        return [dict(r) for r in rows]

    def next_export(self) -> dict[str, Any] | None:
        """The oldest one to make; one that a restart interrupted is still 'running'."""
        row = self.conn().execute("SELECT * FROM exports WHERE status IN ('queued', 'running')"
                                  " ORDER BY created_at LIMIT 1").fetchone()
        return dict(row) if row else None

    def waiting_for_background(self, background: str) -> bool:
        """Whether a video that is still to be made needs it."""
        return self.conn().execute("SELECT 1 FROM exports WHERE background=? AND status IN"
                                   " ('queued', 'running')", (background,)).fetchone() is not None

    def update_export(self, export_id: str, **fields: Any) -> None:
        cols = ", ".join(f"{k}=?" for k in fields)
        self.write(f"UPDATE exports SET {cols} WHERE id=?", (*fields.values(), export_id))

    def delete_export(self, export_id: str) -> None:
        self.write("DELETE FROM exports WHERE id=?", (export_id,))

    # backgrounds ---------------------------------------------------------------------
    def add_background(self, background_id: str, name: str, kind: str) -> None:
        self.write("INSERT INTO backgrounds (id, name, kind, created_at) VALUES (?,?,?,?)",
                   (background_id, name, kind, time.time()))

    def backgrounds(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.conn().execute("SELECT * FROM backgrounds"
                                                     " ORDER BY created_at DESC")]

    def delete_background(self, background_id: str) -> None:
        self.write("DELETE FROM backgrounds WHERE id=?", (background_id,))

    def forget_background(self, background: str | None = None) -> None:
        """Songs that use it (or, without one, all songs) go back to the one for all songs."""
        self.write("UPDATE songs SET background=NULL WHERE background IS NOT NULL AND"
                   " (? IS NULL OR background=?)", (background, background))


    # playlists -----------------------------------------------------------------------
    def playlists(self) -> list[dict[str, Any]]:
        rows = self.conn().execute("SELECT id, name, songs, created_at, updated_at FROM playlists"
                                   " WHERE deleted=0 ORDER BY created_at")
        return [dict(r) | {"songs": json.loads(r["songs"])} for r in rows]

    def deleted_playlists(self) -> list[str]:
        return [r["id"] for r in self.conn().execute("SELECT id FROM playlists WHERE deleted=1")]

    def save_playlist(self, playlist_id: str, name: str, songs: list[dict[str, str]]) -> bool:
        """Makes or changes it; False if it was deleted (on any device)."""
        now = time.time()
        cur = self.write(
            "INSERT INTO playlists (id, name, songs, created_at, updated_at) VALUES (?,?,?,?,?)"
            " ON CONFLICT(id) DO UPDATE SET name=excluded.name, songs=excluded.songs,"
            " updated_at=excluded.updated_at WHERE deleted=0",
            (playlist_id, name, json.dumps(songs, ensure_ascii=False), now, now))
        return cur.rowcount > 0

    def delete_playlist(self, playlist_id: str) -> None:
        now = time.time()
        self.write("INSERT INTO playlists (id, name, created_at, updated_at, deleted)"
                   " VALUES (?, '', ?, ?, 1) ON CONFLICT(id) DO UPDATE SET deleted=1, songs='[]',"
                   " updated_at=excluded.updated_at", (playlist_id, now, now))

    # singers' pictures ------------------------------------------------------------------
    def singers(self) -> dict[str, dict[str, Any]]:
        return {r["key"]: dict(r) for r in self.conn().execute("SELECT * FROM singers")}

    def found_singer(self, key: str, name: str, picture: str | None, source: str | None,
                     page: str | None, free: bool, refused: bool = False) -> None:
        self.write("INSERT OR REPLACE INTO singers (key, name, picture, source, page, free,"
                   " refused, found_at) VALUES (?,?,?,?,?,?,?,?)",
                   (key, name, picture, source, page, int(free), int(refused), time.time()))

    # the radio's presenter --------------------------------------------------------------
    def add_radio_clip(self, name: str, language: str, text: str, voice: str, model: str) -> None:
        self.write("INSERT OR REPLACE INTO radio_clips (name, language, text, voice, model,"
                   " made_at) VALUES (?,?,?,?,?,?)",
                   (name, language, text, voice, model, time.time()))

    def drop_radio_clip(self, name: str) -> None:
        self.write("DELETE FROM radio_clips WHERE name=?", (name,))


class VersionConflict(Exception):
    def __init__(self, current: int):
        super().__init__(f"lyrics changed since you loaded them (now version {current})")
        self.current = current


def _song(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    d["has_video"] = bool(d["has_video"])
    d["notices"] = json.loads(d["notices"])
    return d
