"""Queryable log storage in sqlite."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Unpack

from arche.logging.levels import Level, LevelLike
from arche.logging.models import LogRecord
from arche.logging.protocols import Codec
from arche.logging.serialization import JsonCodec
from arche.logging.sinks.base import BaseSink, SinkOptions

_SCHEMA = """
CREATE TABLE IF NOT EXISTS logs (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      REAL    NOT NULL,
    level   INTEGER NOT NULL,
    logger  TEXT    NOT NULL,
    payload BLOB    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_logs_ts ON logs (ts);
CREATE INDEX IF NOT EXISTS idx_logs_level ON logs (level);
"""


class SqliteSink(BaseSink):
    """Stores each record (serialized by ``codec``) with indexed columns for querying."""

    def __init__(
        self,
        path: Path | str = "logs/arche-logs.sqlite3",
        *,
        max_rows: int = 100_000,
        prune_every: int = 200,
        codec: Codec | None = None,
        **options: Unpack[SinkOptions],
    ) -> None:
        super().__init__(**options)
        self.codec: Codec = codec or JsonCodec()
        self.max_rows = max_rows
        self._prune_every = max(1, prune_every)
        self._inserts = 0
        target = str(path)
        if target != ":memory:":
            Path(target).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(target, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.executescript(_SCHEMA)

    def _write(self, record: LogRecord) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO logs (ts, level, logger, payload) VALUES (?, ?, ?, ?)",
                (record.timestamp, int(record.level), record.logger, self.codec.encode(record)),
            )
            self._inserts += 1
            if self.max_rows > 0 and self._inserts % self._prune_every == 0:
                self._conn.execute(
                    "DELETE FROM logs WHERE id <= (SELECT MAX(id) FROM logs) - ?",
                    (self.max_rows,),
                )

    def query(
        self,
        *,
        min_level: LevelLike | None = None,
        logger: str | None = None,
        since: float | None = None,
        until: float | None = None,
        limit: int = 100,
        newest_first: bool = True,
    ) -> list[LogRecord]:
        """``logger`` matches that name and everything beneath it."""
        clauses: list[str] = []
        params: list[object] = []
        if min_level is not None:
            clauses.append("level >= ?")
            params.append(int(Level.parse(min_level)))
        if logger is not None:
            prefix = logger + "."
            clauses.append("(logger = ? OR substr(logger, 1, ?) = ?)")
            params.extend([logger, len(prefix), prefix])
        if since is not None:
            clauses.append("ts >= ?")
            params.append(since)
        if until is not None:
            clauses.append("ts <= ?")
            params.append(until)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        order = "DESC" if newest_first else "ASC"
        sql = f"SELECT payload FROM logs{where} ORDER BY id {order} LIMIT ?"  # noqa: S608
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self.codec.decode(row[0]) for row in rows]

    def count(self) -> int:
        with self._lock:
            return int(self._conn.execute("SELECT COUNT(*) FROM logs").fetchone()[0])

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._conn.close()
        super().close()
