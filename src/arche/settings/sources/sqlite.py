"""Persistent overrides in sqlite, with an audit trail of every change."""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path

from arche.settings.errors import SettingsSourceError
from arche.settings.models import HistoryEntry
from arche.settings.protocols import ValueCodec
from arche.settings.serialization import JsonValueCodec

_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS settings_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key TEXT NOT NULL,
    action TEXT NOT NULL,
    value TEXT,
    previous TEXT,
    at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS settings_history_key ON settings_history (key, id);
"""


class SqliteSettingsStore:
    """Implements ``WritableSource`` and ``HistorySource``.

    One connection guarded by a lock, so it is safe to share between threads. ``history_limit``
    bounds the audit table (0 disables it). ``":memory:"`` works for tests.
    """

    def __init__(
        self,
        path: str | Path,
        *,
        codec: ValueCodec | None = None,
        history_limit: int = 1000,
        clock: Callable[[], float] = time.time,
        name: str = "sqlite",
    ) -> None:
        self.name = name
        self._path = str(path)
        self._codec: ValueCodec = codec or JsonValueCodec()
        self._limit = max(0, history_limit)
        self._clock = clock
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None

    def _db(self) -> sqlite3.Connection:
        if self._conn is None:
            in_memory = self._path == ":memory:"
            if not in_memory:
                Path(self._path).parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self._path, check_same_thread=False)
            if not in_memory:
                conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(_SCHEMA)
            self._conn = conn
        return self._conn

    # -- WritableSource -------------------------------------------------------------
    def load(self) -> Mapping[str, object]:
        with self._lock:
            rows = self._db().execute("SELECT key, value FROM settings ORDER BY key").fetchall()
        values: dict[str, object] = {}
        for key, text in rows:
            try:
                values[key] = self._codec.decode(text)
            except ValueError as exc:
                raise SettingsSourceError(self.name, f"corrupt value for {key!r}: {exc}") from exc
        return values

    def save(self, key: str, value: object) -> None:
        text = self._codec.encode(value)
        now = self._clock()
        with self._lock, self._db() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            conn.execute(
                "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
                "updated_at = excluded.updated_at",
                (key, text, now),
            )
            self._record(conn, key, "set", text, None if row is None else row[0], now)

    def remove(self, key: str) -> None:
        now = self._clock()
        with self._lock, self._db() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            if row is None:
                return
            conn.execute("DELETE FROM settings WHERE key = ?", (key,))
            self._record(conn, key, "remove", None, row[0], now)

    # -- HistorySource --------------------------------------------------------------
    def history(self, key: str | None = None, limit: int = 50) -> tuple[HistoryEntry, ...]:
        with self._lock:
            conn = self._db()
            if key is None:
                rows = conn.execute(
                    "SELECT id, key, action, value, previous, at FROM settings_history "
                    "ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, key, action, value, previous, at FROM settings_history "
                    "WHERE key = ? ORDER BY id DESC LIMIT ?",
                    (key, limit),
                ).fetchall()
        return tuple(
            HistoryEntry(row_id, name, action, self._decode(value), self._decode(previous), at)
            for row_id, name, action, value, previous, at in rows
        )

    # -- lifecycle ------------------------------------------------------------------
    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    # -- internals ------------------------------------------------------------------
    def _decode(self, text: str | None) -> object:
        return None if text is None else self._codec.decode(text)

    def _record(
        self,
        conn: sqlite3.Connection,
        key: str,
        action: str,
        value: str | None,
        previous: str | None,
        now: float,
    ) -> None:
        if self._limit == 0:
            return
        conn.execute(
            "INSERT INTO settings_history (key, action, value, previous, at) "
            "VALUES (?, ?, ?, ?, ?)",
            (key, action, value, previous, now),
        )
        conn.execute(
            "DELETE FROM settings_history WHERE id <= (SELECT MAX(id) FROM settings_history) - ?",
            (self._limit,),
        )
