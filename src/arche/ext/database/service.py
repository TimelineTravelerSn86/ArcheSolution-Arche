"""The database service: one guarded sqlite connection, transactions and migrations.

Why one connection behind a lock: for a single-user workbench it is the simplest thing that is
correct (no cross-connection surprises, ``:memory:`` just works), and sqlite allows one writer
at a time anyway. The protocol does not promise it, so a pooled or server-backed adapter can
replace this class later without touching the modules that use ``DatabaseProtocol``.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import Any

from arche.core import DeferredLogger, Health, LogTarget
from arche.ext.database.errors import (
    DatabaseBusyError,
    DatabaseNotStartedError,
    MigrationError,
)
from arche.ext.database.models import AppliedMigration, Migration, split_statements
from arche.ext.database.properties import DatabaseConfig
from arche.pool.errors import PoolClosedError, PoolFullError
from arche.pool.protocols import PoolProtocol

_TABLE = """
CREATE TABLE IF NOT EXISTS arche_migrations (
    module     TEXT    NOT NULL,
    version    INTEGER NOT NULL,
    name       TEXT    NOT NULL,
    checksum   TEXT    NOT NULL,
    applied_at REAL    NOT NULL,
    PRIMARY KEY (module, version)
)
"""


class DatabaseService:
    """Implements ``DatabaseProtocol``. Nothing opens until ``open()``."""

    def __init__(
        self,
        config: DatabaseConfig,
        *,
        logger: LogTarget | None = None,
        pool: PoolProtocol | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._config = config
        self._pool = pool
        self._clock = clock
        self._log = DeferredLogger()
        if logger is not None:
            self._log.attach(logger)
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        self._depth = 0
        self._registry: dict[str, tuple[Migration, ...]] = {}
        self._opened_path = ""

    # -- wiring ---------------------------------------------------------------------
    def attach_logger(self, logger: LogTarget) -> None:
        self._log.attach(logger)

    def use_pool(self, pool: PoolProtocol | None) -> None:
        self._pool = pool

    # -- lifecycle ------------------------------------------------------------------
    def open(self) -> None:
        with self._lock:
            if self._conn is not None:
                return
            config = self._config
            path = config.path
            memory = path == ":memory:" or path.startswith("file:")
            if not memory:
                path = str(Path(path).expanduser())
                Path(path).parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(
                path,
                timeout=config.busy_timeout,
                check_same_thread=False,
                isolation_level=None,  # we issue BEGIN/COMMIT ourselves
                uri=path.startswith("file:"),
            )
            conn.row_factory = sqlite3.Row
            try:
                conn.execute(f"PRAGMA foreign_keys = {'ON' if config.foreign_keys else 'OFF'}")
                if config.wal and not memory:
                    conn.execute("PRAGMA journal_mode = WAL")
                    conn.execute("PRAGMA synchronous = NORMAL")
                conn.execute(_TABLE)
            except sqlite3.Error:
                conn.close()
                raise
            self._conn = conn
            self._opened_path = path
        self._log.info("database opened", path=path, wal=config.wal and not memory)

    def close(self) -> None:
        with self._lock:
            conn, self._conn = self._conn, None
            if conn is None:
                return
            with contextlib.suppress(sqlite3.Error):
                if self._config.wal:
                    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.close()
        self._log.info("database closed", path=self._opened_path)

    # -- DatabaseProtocol -----------------------------------------------------------
    @property
    def path(self) -> str:
        return self._opened_path or self._config.path

    @property
    def is_open(self) -> bool:
        return self._conn is not None

    def _need(self) -> sqlite3.Connection:
        conn = self._conn
        if conn is None:
            raise DatabaseNotStartedError(
                "the database is not open (is the extension in the engine?)"
            )
        return conn

    @contextlib.contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            yield self._need()

    @contextlib.contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = self._need()
            if self._depth == 0:
                conn.execute("BEGIN IMMEDIATE")
                self._depth = 1
                try:
                    yield conn
                    conn.execute("COMMIT")
                except BaseException:
                    with contextlib.suppress(sqlite3.Error):
                        conn.execute("ROLLBACK")
                    raise
                finally:
                    self._depth = 0
            else:
                savepoint = f"arche_sp_{self._depth}"
                conn.execute(f"SAVEPOINT {savepoint}")
                self._depth += 1
                try:
                    yield conn
                    conn.execute(f"RELEASE {savepoint}")
                except BaseException:
                    with contextlib.suppress(sqlite3.Error):
                        conn.execute(f"ROLLBACK TO {savepoint}")
                        conn.execute(f"RELEASE {savepoint}")
                    raise
                finally:
                    self._depth -= 1

    async def run(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
        pool = self._pool
        if pool is not None and not pool.closed:
            try:
                view = pool.with_options(name="database", timeout=0, retries=0)
                return await view.run(fn, *args, **kwargs)
            except PoolFullError as exc:
                raise DatabaseBusyError("the task pool is full; try again in a moment") from exc
            except PoolClosedError:
                pass  # shutting down: finish the work the plain way
        call = functools.partial(fn, *args, **kwargs)
        return await asyncio.get_running_loop().run_in_executor(None, call)

    def ping(self) -> float:
        started = time.perf_counter()
        with self.read() as conn:
            conn.execute("SELECT 1").fetchone()
        return time.perf_counter() - started

    # -- migrations -----------------------------------------------------------------
    def register_migrations(self, module: str, migrations: Sequence[Migration]) -> None:
        if not module:
            raise ValueError("a module name is required")
        ordered = tuple(sorted(migrations, key=lambda m: m.version))
        versions = [m.version for m in ordered]
        if any(v < 1 for v in versions) or len(set(versions)) != len(versions):
            raise MigrationError(f"{module}: versions must be unique and start at 1")
        for migration in ordered:
            try:
                split_statements(migration.sql)
            except ValueError as exc:
                raise MigrationError(f"{module}: migration {migration.version}: {exc}") from exc
        with self._lock:
            existing = self._registry.get(module)
            if existing == ordered:
                return  # connecting twice is harmless
            if existing is not None:
                raise MigrationError(f"{module}: migrations were already registered differently")
            self._registry[module] = ordered
            started = self._conn is not None
        if started and self._config.auto_migrate:
            self.migrate()

    def schema_version(self, module: str) -> int:
        with self.read() as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(version), 0) FROM arche_migrations WHERE module = ?", (module,)
            ).fetchone()
        return int(row[0])

    def applied_migrations(self) -> tuple[AppliedMigration, ...]:
        with self.read() as conn:
            rows = conn.execute(
                "SELECT module, version, name, checksum, applied_at FROM arche_migrations "
                "ORDER BY module, version"
            ).fetchall()
        return tuple(AppliedMigration(*tuple(row)) for row in rows)

    def pending(self) -> tuple[tuple[str, Migration], ...]:
        """``(module, migration)`` pairs still to apply. Raises if the history does not fit."""
        with self.read() as conn:
            found: list[tuple[str, Migration]] = []
            for module, migrations in self._registry.items():
                found += [(module, m) for m in self._unapplied(conn, module, migrations)]
        return tuple(found)

    def verify(self) -> None:
        """Fail if anything is pending (for ``db_auto_migrate = false``)."""
        waiting = self.pending()
        if waiting:
            names = ", ".join(f"{module} #{m.version} ({m.name})" for module, m in waiting)
            raise MigrationError(
                f"the schema is out of date and db_auto_migrate is off; pending: {names}"
            )

    def migrate(self) -> tuple[AppliedMigration, ...]:
        """Apply every pending migration, each in its own transaction. Returns what ran."""
        applied: list[AppliedMigration] = []
        with self._lock:
            for module, migrations in list(self._registry.items()):
                with self.read() as conn:
                    todo = self._unapplied(conn, module, migrations)
                for migration in todo:
                    if (record := self._apply(module, migration)) is not None:
                        applied.append(record)
        return tuple(applied)

    @staticmethod
    def _unapplied(
        conn: sqlite3.Connection, module: str, migrations: Sequence[Migration]
    ) -> list[Migration]:
        rows = conn.execute(
            "SELECT version, name, checksum FROM arche_migrations WHERE module = ?", (module,)
        ).fetchall()
        done = {int(row["version"]): row for row in rows}
        known = {m.version: m for m in migrations}
        for version, row in done.items():
            migration = known.get(version)
            if migration is None:
                raise MigrationError(
                    f"{module}: the database has migration {version} ({row['name']}) that this "
                    "code does not know; refusing to run older code against a newer schema"
                )
            if migration.checksum != row["checksum"]:
                raise MigrationError(
                    f"{module}: migration {version} ({migration.name}) was edited after it was "
                    "applied; add a new migration instead"
                )
        newest = max(done, default=0)
        todo = [m for m in migrations if m.version not in done]
        for migration in todo:
            if migration.version < newest:
                raise MigrationError(
                    f"{module}: migration {migration.version} ({migration.name}) is older than "
                    f"the applied {newest}; new migrations need a higher version"
                )
        return todo

    def _apply(self, module: str, migration: Migration) -> AppliedMigration | None:
        """Apply one migration, or return None if another process got there first.

        Several server processes starting together all find the same migration pending. The
        transaction takes the write lock before anything else (``BEGIN IMMEDIATE``), so the
        check below, made inside it, sees what the winner committed: exactly one applies it and
        the rest move on instead of failing on "table already exists"."""
        started = time.perf_counter()
        record = AppliedMigration(
            module, migration.version, migration.name, migration.checksum, self._clock()
        )
        try:
            with self.transaction() as conn:
                row = conn.execute(
                    "SELECT checksum FROM arche_migrations WHERE module = ? AND version = ?",
                    (module, migration.version),
                ).fetchone()
                if row is not None:
                    if row["checksum"] != migration.checksum:
                        raise MigrationError(
                            f"{module}: migration {migration.version} ({migration.name}) was "
                            "applied by another process with different contents"
                        )
                    self._log.info(
                        "migration already applied by another process",
                        module=module,
                        version=migration.version,
                    )
                    return None
                for statement in split_statements(migration.sql):
                    conn.execute(statement)
                conn.execute(
                    "INSERT INTO arche_migrations (module, version, name, checksum, applied_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (
                        module,
                        migration.version,
                        migration.name,
                        migration.checksum,
                        record.applied_at,
                    ),
                )
        except sqlite3.Error as exc:
            self._log.error(
                "migration failed", module=module, version=migration.version, error=str(exc)
            )
            raise MigrationError(
                f"{module}: migration {migration.version} ({migration.name}) failed: {exc}"
            ) from exc
        self._log.info(
            "migration applied",
            module=module,
            version=migration.version,
            name=migration.name,
            duration_ms=round((time.perf_counter() - started) * 1000, 2),
        )
        return record

    # -- health ---------------------------------------------------------------------
    def health(self) -> Health:
        if self._conn is None:
            return Health.down("not open", path=self.path)
        try:
            latency = self.ping()
            versions = {module: self.schema_version(module) for module in list(self._registry)}
            waiting = len(self.pending())
        except (sqlite3.Error, MigrationError) as exc:
            return Health.down(str(exc), path=self.path)
        data: dict[str, object] = {
            "path": self.path,
            "latency_ms": round(latency * 1000, 3),
            "schema": versions,
        }
        if waiting:
            return Health.degraded(f"{waiting} migration(s) pending", **data)
        return Health.ok("", **data)
