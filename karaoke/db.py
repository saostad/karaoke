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
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS steps (
    song_id TEXT NOT NULL REFERENCES songs(id) ON DELETE CASCADE,
    name TEXT NOT NULL,                      -- download | extract | separate | transcribe | align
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
    source TEXT NOT NULL,                    -- whisper | aligner | human | agent | file
    model TEXT,
    note TEXT,
    created_at REAL NOT NULL,
    PRIMARY KEY (song_id, version)
);
"""

STEP_NAMES = ("download", "extract", "separate", "transcribe", "align")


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
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS songs_source_url ON songs(source_url)"
                  " WHERE source_url IS NOT NULL")
        # Songs from before the download step existed came from files.
        c.execute("INSERT OR IGNORE INTO steps (song_id, name, status)"
                  " SELECT id, 'download', 'skipped' FROM songs")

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


class VersionConflict(Exception):
    def __init__(self, current: int):
        super().__init__(f"lyrics changed since you loaded them (now version {current})")
        self.current = current


def _song(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    d["has_video"] = bool(d["has_video"])
    d["notices"] = json.loads(d["notices"])
    return d
