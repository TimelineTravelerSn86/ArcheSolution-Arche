"""Fair-use allowances kept in the database, so that every server process on the machine draws
on the same ones.

One request is one short write transaction. ``BEGIN IMMEDIATE`` (what ``transaction()`` does)
takes SQLite's write lock before the allowance is read, so two processes can never both see the
last unit as free: the check and the spend are one step.

    Proposition 12.8. However many processes share the database, the allowance admitted for
    one (rule, key) over any period is what a single process would have admitted.

The clock is the wall clock, because a monotonic clock means nothing outside its own process.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from arche.ext.database import DatabaseProtocol, Migration

MODULE = "arche.limits"
MIGRATIONS = (
    Migration(
        1,
        "shared allowances",
        """
        CREATE TABLE limits_buckets (
            rule    TEXT NOT NULL,
            key     TEXT NOT NULL,
            tokens  REAL NOT NULL,
            stamp   REAL NOT NULL,
            full_at REAL NOT NULL,
            PRIMARY KEY (rule, key)
        ) WITHOUT ROWID;
        CREATE INDEX limits_buckets_full_at ON limits_buckets (full_at);
        """,
    ),
)
_EPSILON = 1e-9
_PRUNE_EVERY = 60.0  # seconds between sweeps of allowances that have filled up again


@dataclass(frozen=True, slots=True)
class Taken:
    admitted: bool
    tokens: float  # what is left after the decision


class DatabaseBuckets:
    def __init__(
        self,
        database: DatabaseProtocol,
        max_keys: Callable[[], int],
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._db = database
        self._max_keys = max_keys
        self.clock = clock
        self._last_prune = 0.0

    def take(
        self, rule: str, key: str, *, capacity: float, per_second: float, cost: float
    ) -> Taken:
        now = self.clock()
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT tokens, stamp FROM limits_buckets WHERE rule = ? AND key = ?", (rule, key)
            ).fetchone()
            if row is None:
                tokens, stamp = capacity, now
            else:
                elapsed = max(0.0, now - row["stamp"])
                tokens = min(capacity, row["tokens"] + elapsed * per_second)
                stamp = max(row["stamp"], now)  # a clock that steps back gives nothing
            admitted = tokens + _EPSILON >= cost
            if admitted:
                tokens = max(0.0, tokens - cost)
            conn.execute(
                "INSERT INTO limits_buckets (rule, key, tokens, stamp, full_at) "
                "VALUES (?, ?, ?, ?, ?) ON CONFLICT (rule, key) DO UPDATE SET "
                "tokens = excluded.tokens, stamp = excluded.stamp, full_at = excluded.full_at",
                (rule, key, tokens, stamp, stamp + (capacity - tokens) / per_second),
            )
            if now - self._last_prune >= _PRUNE_EVERY:
                self._last_prune = now
                self._prune(conn, now)
        return Taken(admitted, tokens)

    def _prune(self, conn: object, now: float) -> None:
        """Forget allowances that are whole again (they are the same as a new one), and, if the
        table is still over its limit, the longest idle."""
        execute = conn.execute  # type: ignore[attr-defined]
        execute("DELETE FROM limits_buckets WHERE full_at <= ?", (now,))
        excess = execute("SELECT COUNT(*) FROM limits_buckets").fetchone()[0] - self._max_keys()
        if excess > 0:
            execute(
                "DELETE FROM limits_buckets WHERE (rule, key) IN "
                "(SELECT rule, key FROM limits_buckets ORDER BY stamp LIMIT ?)",
                (excess,),
            )

    def count(self) -> int:
        with self._db.read() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM limits_buckets").fetchone()[0])
