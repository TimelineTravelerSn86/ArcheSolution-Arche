"""Plain data of the database extension."""

from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass


def split_statements(sql: str) -> list[str]:
    """Split a script into complete statements.

    ``sqlite3.executescript`` commits any open transaction first, which would make a migration
    non-atomic. Running statement by statement inside our own transaction avoids that.
    ``complete_statement`` understands triggers and quoting, so a ``;`` inside ``BEGIN ... END``
    or a string literal is safe.
    """
    statements: list[str] = []
    start = 0
    for index, char in enumerate(sql):
        # a ';' ends a statement only if sqlite agrees (not inside a string, comment or trigger)
        if char == ";" and sqlite3.complete_statement(sql[start : index + 1]):
            statements.append(sql[start : index + 1].strip())
            start = index + 1
    leftover = sql[start:]
    lines = [line for line in leftover.splitlines() if line.strip()]
    # a trailing comment is fine; anything else is a statement missing its semicolon
    if lines and not all(line.lstrip().startswith("--") for line in lines):
        raise ValueError(f"the script ends with an incomplete statement: {leftover.strip()[:60]!r}")
    return statements


@dataclass(frozen=True, slots=True)
class Migration:
    """One step of a module's schema. ``version`` counts up from 1; never edit one that has run."""

    version: int
    name: str
    sql: str

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.sql.strip().encode()).hexdigest()[:16]


@dataclass(frozen=True, slots=True)
class AppliedMigration:
    module: str
    version: int
    name: str
    checksum: str
    applied_at: float
