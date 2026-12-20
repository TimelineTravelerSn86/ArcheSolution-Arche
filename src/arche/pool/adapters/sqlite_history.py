"""A pool observer that records every finished task in sqlite, with bounded retention."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Sequence
from pathlib import Path

from arche.pool.models import FINAL_EVENTS, TaskEvent, TaskState

_SCHEMA = """
CREATE TABLE IF NOT EXISTS pool_tasks (
    row_id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    lane TEXT NOT NULL,
    state TEXT NOT NULL,
    attempts INTEGER NOT NULL,
    submitted_at REAL NOT NULL,
    started_at REAL,
    finished_at REAL,
    duration REAL,
    error TEXT
);
CREATE INDEX IF NOT EXISTS pool_tasks_state ON pool_tasks (state, row_id);
"""

_COLUMNS = (
    "task_id, name, lane, state, attempts, submitted_at, started_at, finished_at, duration, error"
)


class SqliteHistory:
    """Implements ``PoolObserver``. One connection behind a lock; safe to share.

    ``max_rows`` bounds the table (0 = no limit). ``":memory:"`` works for tests.
    """

    def __init__(self, path: str | Path, *, max_rows: int = 10_000) -> None:
        self._path = str(path)
        self._max_rows = max(0, max_rows)
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None

    def _db(self) -> sqlite3.Connection:
        if self._conn is None:
            if self._path != ":memory:":
                Path(self._path).parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self._path, check_same_thread=False)
            if self._path != ":memory:":
                conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(_SCHEMA)
            self._conn = conn
        return self._conn

    def on_event(self, event: TaskEvent) -> None:
        info = event.info
        if event.kind not in FINAL_EVENTS or info is None:
            return
        row = (
            info.id,
            info.name,
            str(info.lane),
            str(info.state),
            info.attempts,
            info.submitted_at,
            info.started_at,
            info.finished_at,
            info.duration,
            info.error,
        )
        with self._lock, self._db() as conn:
            conn.execute(
                f"INSERT INTO pool_tasks ({_COLUMNS}) VALUES (?,?,?,?,?,?,?,?,?,?)",  # noqa: S608
                row,
            )
            if self._max_rows:
                conn.execute(
                    "DELETE FROM pool_tasks "
                    "WHERE row_id <= (SELECT MAX(row_id) FROM pool_tasks) - ?",
                    (self._max_rows,),
                )

    def query(
        self, *, state: TaskState | str | None = None, limit: int = 50
    ) -> Sequence[dict[str, object]]:
        """Recorded tasks, newest first, optionally only those that ended in ``state``."""
        sql = f"SELECT {_COLUMNS} FROM pool_tasks"  # noqa: S608
        params: list[object] = []
        if state is not None:
            sql += " WHERE state = ?"
            params.append(str(state))
        sql += " ORDER BY row_id DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            cursor = self._db().execute(sql, params)
            names = [column[0] for column in cursor.description]
            return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None
