"""Every contract of the database extension."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from typing import Any, Protocol, runtime_checkable

from arche.ext.database.models import AppliedMigration, Migration


@runtime_checkable
class DatabaseSettings(Protocol):
    """The settings this module reserves (missing keys fall back to ``DatabaseConfig``)."""

    @property
    def db_path(self) -> str: ...

    @property
    def db_busy_timeout(self) -> float: ...

    @property
    def db_wal(self) -> bool: ...

    @property
    def db_foreign_keys(self) -> bool: ...

    @property
    def db_auto_migrate(self) -> bool: ...


@runtime_checkable
class DatabaseProtocol(Protocol):
    """What modules depend on when they need to store things.

    One connection serves everyone, guarded by a lock, so calls are serialised. Keep
    transactions short and never ``await`` inside one: use ``run`` to move a whole
    synchronous unit of work off the event loop instead.
    """

    @property
    def path(self) -> str: ...

    @property
    def is_open(self) -> bool: ...

    def transaction(self) -> AbstractContextManager[sqlite3.Connection]:
        """Atomic: commits on success, rolls back on an exception. Nested use becomes a
        savepoint, so a helper may open its own."""
        ...

    def read(self) -> AbstractContextManager[sqlite3.Connection]:
        """The connection for queries that need no transaction of their own."""
        ...

    async def run(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
        """Call ``fn(*args, **kwargs)`` on a worker thread and await the result."""
        ...

    def register_migrations(self, module: str, migrations: Sequence[Migration]) -> None:
        """Declare a module's schema. Applied at start-up (or at once if already started)."""
        ...

    def schema_version(self, module: str) -> int:
        """The highest migration applied for ``module`` (0 for none)."""
        ...

    def applied_migrations(self) -> tuple[AppliedMigration, ...]: ...

    def ping(self) -> float:
        """Seconds a trivial query took; raises if the database does not answer."""
        ...
