"""The database service on its own: connection, transactions, migrations, running off-loop."""

import asyncio
import sqlite3
import threading
from types import SimpleNamespace

import pytest

from arche.ext.database import (
    DatabaseBusyError,
    DatabaseConfig,
    DatabaseNotStartedError,
    DatabaseService,
    Migration,
    MigrationError,
    split_statements,
)
from arche.pool.errors import PoolClosedError, PoolFullError


def make(path=":memory:", **settings):
    config = DatabaseConfig(SimpleNamespace(db_path=path, **settings))
    service = DatabaseService(config)
    service.open()
    return service


CREATE = Migration(1, "create", "CREATE TABLE t (a INTEGER NOT NULL);")


# -- statements ---------------------------------------------------------------------------
def test_a_script_is_split_into_complete_statements():
    sql = "CREATE TABLE a (x);\n-- a comment\nINSERT INTO a VALUES (1);\n"
    assert split_statements(sql) == [
        "CREATE TABLE a (x);",
        "-- a comment\nINSERT INTO a VALUES (1);",
    ]


def test_several_statements_on_one_line_are_still_split():
    assert split_statements("SELECT 1; SELECT 2;") == ["SELECT 1;", "SELECT 2;"]


def test_a_semicolon_inside_a_string_or_comment_does_not_end_a_statement():
    sql = "INSERT INTO a VALUES ('x;y');\nSELECT 1; -- not; the end\n"
    assert split_statements(sql) == ["INSERT INTO a VALUES ('x;y');", "SELECT 1;"]


def test_a_trigger_body_is_one_statement_despite_its_inner_semicolons():
    sql = "CREATE TRIGGER g AFTER INSERT ON a BEGIN SELECT 1; SELECT 2; END;\nSELECT 3;"
    assert len(split_statements(sql)) == 2


def test_a_trailing_comment_is_fine_but_a_missing_semicolon_is_not():
    assert split_statements("SELECT 1;\n-- done") == ["SELECT 1;"]
    with pytest.raises(ValueError, match="incomplete"):
        split_statements("SELECT 1;\nSELECT 2")


def test_the_checksum_ignores_surrounding_whitespace_but_not_content():
    assert Migration(1, "a", "SELECT 1;").checksum == Migration(1, "b", "\n SELECT 1;\n").checksum
    assert Migration(1, "a", "SELECT 1;").checksum != Migration(1, "a", "SELECT 2;").checksum


# -- connection ---------------------------------------------------------------------------
def test_nothing_works_before_open_or_after_close():
    service = DatabaseService(DatabaseConfig(SimpleNamespace(db_path=":memory:")))
    assert not service.is_open
    with pytest.raises(DatabaseNotStartedError):
        service.ping()
    service.open()
    assert service.is_open
    service.close()
    with pytest.raises(DatabaseNotStartedError), service.read():
        pass


def test_close_really_closes_the_underlying_connection():
    service = make()
    connection = service._conn
    service.close()
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        connection.execute("SELECT 1")


def test_open_and_close_are_idempotent():
    service = make()
    service.open()
    service.close()
    service.close()
    assert not service.is_open


def test_a_file_database_creates_its_folder_and_uses_wal(tmp_path):
    path = tmp_path / "deep" / "er" / "app.sqlite3"
    service = make(str(path))
    with service.read() as conn:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    assert path.exists() and mode == "wal"
    service.close()


def test_wal_can_be_switched_off(tmp_path):
    service = make(str(tmp_path / "a.sqlite3"), db_wal=False)
    with service.read() as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] != "wal"
    service.close()


def test_foreign_keys_are_enforced_unless_switched_off():
    ddl = "CREATE TABLE p (id INTEGER PRIMARY KEY); CREATE TABLE c (p REFERENCES p (id));"
    on = make()
    with on.transaction() as conn:
        for statement in split_statements(ddl):
            conn.execute(statement)
    with pytest.raises(sqlite3.IntegrityError), on.transaction() as conn:
        conn.execute("INSERT INTO c VALUES (99)")
    off = make(db_foreign_keys=False)
    with off.transaction() as conn:
        for statement in split_statements(ddl):
            conn.execute(statement)
        conn.execute("INSERT INTO c VALUES (99)")  # allowed


def test_data_survives_a_reopen(tmp_path):
    path = str(tmp_path / "keep.sqlite3")
    first = make(path)
    first.register_migrations("m", [CREATE])
    first.migrate()
    with first.transaction() as conn:
        conn.execute("INSERT INTO t VALUES (7)")
    first.close()
    second = make(path)
    with second.read() as conn:
        assert conn.execute("SELECT a FROM t").fetchone()[0] == 7


# -- transactions -------------------------------------------------------------------------
def prepared():
    service = make()
    service.register_migrations("m", [CREATE])
    service.migrate()
    return service


def count(service):
    with service.read() as conn:
        return conn.execute("SELECT COUNT(*) FROM t").fetchone()[0]


def test_a_transaction_commits_on_success_and_rolls_back_on_error():
    service = prepared()
    with service.transaction() as conn:
        conn.execute("INSERT INTO t VALUES (1)")
    with pytest.raises(RuntimeError), service.transaction() as conn:
        conn.execute("INSERT INTO t VALUES (2)")
        raise RuntimeError("boom")
    assert count(service) == 1


def test_a_failing_statement_rolls_the_whole_transaction_back():
    service = prepared()
    with pytest.raises(sqlite3.IntegrityError), service.transaction() as conn:
        conn.execute("INSERT INTO t VALUES (1)")
        conn.execute("INSERT INTO t VALUES (NULL)")
    assert count(service) == 0


def test_a_nested_transaction_is_a_savepoint_that_can_fail_alone():
    service = prepared()
    with service.transaction() as outer:
        outer.execute("INSERT INTO t VALUES (1)")
        with pytest.raises(RuntimeError), service.transaction() as inner:
            inner.execute("INSERT INTO t VALUES (2)")
            raise RuntimeError("inner only")
        outer.execute("INSERT INTO t VALUES (3)")
    with service.read() as conn:
        assert [r[0] for r in conn.execute("SELECT a FROM t ORDER BY a")] == [1, 3]


def test_an_outer_failure_undoes_a_nested_success():
    service = prepared()
    with pytest.raises(RuntimeError), service.transaction() as outer:
        outer.execute("INSERT INTO t VALUES (1)")
        with service.transaction() as inner:
            inner.execute("INSERT INTO t VALUES (2)")
        raise RuntimeError("outer")
    assert count(service) == 0


def test_the_service_is_usable_after_a_failed_transaction():
    service = prepared()
    with pytest.raises(RuntimeError), service.transaction():
        raise RuntimeError("x")
    with service.transaction() as conn:
        conn.execute("INSERT INTO t VALUES (1)")
    assert count(service) == 1


def test_concurrent_writers_never_lose_an_update():
    service = prepared()
    with service.transaction() as conn:
        conn.execute("INSERT INTO t VALUES (0)")

    def bump():
        for _ in range(50):
            with service.transaction() as conn:
                value = conn.execute("SELECT a FROM t").fetchone()[0]
                conn.execute("UPDATE t SET a = ?", (value + 1,))

    threads = [threading.Thread(target=bump) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    with service.read() as conn:
        assert conn.execute("SELECT a FROM t").fetchone()[0] == 300


# -- migrations ---------------------------------------------------------------------------
def test_migrations_apply_once_in_order_and_are_recorded():
    service = make(db_auto_migrate=False)
    service.register_migrations(
        "m",
        [Migration(2, "more", "ALTER TABLE t ADD COLUMN b TEXT;"), CREATE],  # given out of order
    )
    applied = service.migrate()
    assert [(a.module, a.version) for a in applied] == [("m", 1), ("m", 2)]
    assert service.schema_version("m") == 2 and service.schema_version("other") == 0
    assert service.migrate() == ()  # nothing left
    assert [m.name for m in service.applied_migrations()] == ["create", "more"]


def test_registering_after_open_applies_at_once_when_auto_migrating():
    service = make()
    service.register_migrations("late", [CREATE])
    assert service.schema_version("late") == 1


def test_registering_after_open_waits_when_auto_migrate_is_off():
    service = make(db_auto_migrate=False)
    service.register_migrations("late", [CREATE])
    assert service.schema_version("late") == 0
    assert [(m, mig.version) for m, mig in service.pending()] == [("late", 1)]
    with pytest.raises(MigrationError, match="pending: late #1"):
        service.verify()
    service.migrate()
    service.verify()


def test_registering_the_same_migrations_twice_is_harmless_but_a_different_set_is_not():
    service = make()
    service.register_migrations("m", [CREATE])
    service.register_migrations("m", [CREATE])
    with pytest.raises(MigrationError, match="already registered differently"):
        service.register_migrations("m", [Migration(1, "create", "CREATE TABLE other (a);")])


@pytest.mark.parametrize("versions", [[0], [-1], [1, 1]])
def test_versions_must_be_positive_and_unique(versions):
    service = make()
    with pytest.raises(MigrationError, match="unique and start at 1"):
        service.register_migrations("m", [Migration(v, "x", "SELECT 1;") for v in versions])


def test_a_script_with_a_missing_semicolon_is_refused_when_registered():
    with pytest.raises(MigrationError, match="incomplete"):
        make().register_migrations("m", [Migration(1, "bad", "SELECT 1")])


def test_an_edited_migration_is_detected(tmp_path):
    path = str(tmp_path / "x.sqlite3")
    first = make(path)
    first.register_migrations("m", [CREATE])
    first.migrate()
    first.close()
    second = make(path)
    with pytest.raises(MigrationError, match="edited after it was applied"):
        second.register_migrations("m", [Migration(1, "create", "CREATE TABLE t (a TEXT);")])


def test_a_database_newer_than_the_code_is_refused(tmp_path):
    path = str(tmp_path / "x.sqlite3")
    first = make(path)
    first.register_migrations("m", [CREATE, Migration(2, "two", "SELECT 1;")])
    first.migrate()
    first.close()
    older = make(path)
    with pytest.raises(MigrationError, match="does not know"):
        older.register_migrations("m", [CREATE])


def test_a_new_migration_must_not_be_older_than_one_already_applied():
    service = make(db_auto_migrate=False)
    service.register_migrations("a", [CREATE, Migration(3, "three", "SELECT 1;")])
    service.migrate()
    # simulate code that later adds version 2: it was never applied, 3 already was
    service._registry["a"] = (
        CREATE,
        Migration(2, "two", "SELECT 1;"),
        Migration(3, "three", "SELECT 1;"),
    )
    with pytest.raises(MigrationError, match="older than the applied 3"):
        service.migrate()


def test_a_failing_migration_changes_nothing_and_stops_the_rest():
    service = make(db_auto_migrate=False)
    service.register_migrations(
        "m",
        [
            CREATE,
            Migration(2, "half", "ALTER TABLE t ADD COLUMN b TEXT;\nINSERT INTO nope VALUES (1);"),
            Migration(3, "never", "ALTER TABLE t ADD COLUMN c TEXT;"),
        ],
    )
    with pytest.raises(MigrationError, match=r"migration 2 \(half\) failed"):
        service.migrate()
    assert service.schema_version("m") == 1  # 1 stays applied, 2 left no trace, 3 never ran
    with service.read() as conn:
        columns = [row[1] for row in conn.execute("PRAGMA table_info(t)")]
    assert columns == ["a"]


def test_each_module_has_its_own_version_line():
    service = make()
    service.register_migrations("one", [CREATE])
    service.register_migrations("two", [Migration(1, "make u", "CREATE TABLE u (b);")])
    service.migrate()
    assert service.schema_version("one") == service.schema_version("two") == 1


# -- running off the loop -----------------------------------------------------------------
class FakeView:
    def __init__(self, pool):
        self.pool = pool

    async def run(self, fn, *args, **kwargs):
        self.pool.calls.append((fn, args, kwargs))
        if self.pool.error:
            raise self.pool.error
        return fn(*args, **kwargs)


class FakePool:
    def __init__(self, error=None, closed=False):
        self.error, self.closed, self.calls, self.options = error, closed, [], None

    def with_options(self, **options):
        self.options = options
        return FakeView(self)


def test_run_uses_a_worker_thread_without_a_pool():
    service = make()
    main = threading.get_ident()
    assert asyncio.run(service.run(threading.get_ident)) != main
    assert asyncio.run(service.run(lambda a, b=0: a + b, 1, b=2)) == 3


def test_run_goes_through_the_pool_when_there_is_one():
    service, pool = make(), FakePool()
    service.use_pool(pool)
    assert asyncio.run(service.run(lambda a, b=0: a + b, 1, b=2)) == 3
    assert len(pool.calls) == 1
    assert pool.options == {"name": "database", "timeout": 0, "retries": 0}


def test_a_full_pool_becomes_a_busy_error():
    service = make()
    service.use_pool(FakePool(error=PoolFullError("thread", 4)))
    with pytest.raises(DatabaseBusyError):
        asyncio.run(service.run(lambda: 1))


def test_a_closing_pool_does_not_stop_work_that_is_already_underway():
    service = make()
    service.use_pool(FakePool(error=PoolClosedError("closed")))
    assert asyncio.run(service.run(lambda: 5)) == 5
    service.use_pool(FakePool(closed=True))
    assert asyncio.run(service.run(lambda: 6)) == 6


def test_errors_from_the_work_itself_pass_through_untouched():
    service = make()
    with pytest.raises(ZeroDivisionError):
        asyncio.run(service.run(lambda: 1 / 0))


# -- health -------------------------------------------------------------------------------
def test_health_reports_latency_schema_and_pending_work():
    service = make(db_auto_migrate=False)
    assert service.health().status.value == "ok"
    service.register_migrations("m", [CREATE])
    health = service.health()
    assert health.status.value == "degraded" and "1 migration(s) pending" in health.detail
    service.migrate()
    health = service.health()
    assert health.status.value == "ok" and health.data["schema"] == {"m": 1}
    service.close()
    assert service.health().status.value == "down"


def test_the_defaults_are_conservative_and_documented():
    config = DatabaseConfig(None)
    assert (config.path, config.wal, config.foreign_keys, config.auto_migrate) == (
        "state/arche.sqlite3",
        True,
        True,
        True,
    )
    assert all(spec.doc for spec in DatabaseConfig.specs())


# -- several server processes starting together --------------------------------------------------------
def test_processes_that_start_together_apply_each_migration_exactly_once(tmp_path):
    path = str(tmp_path / "shared.sqlite3")
    migrations = [CREATE, Migration(2, "more", "CREATE TABLE u (b INTEGER);")]
    workers = 6
    barrier = threading.Barrier(workers)
    errors = []

    def start():
        service = make(path)
        try:
            barrier.wait()  # every one of them finds both migrations pending at the same moment
            service.register_migrations("app", migrations)  # which applies them when it is open
        except Exception as exc:  # before the fix: "table t already exists"
            errors.append(exc)

    threads = [threading.Thread(target=start) for _ in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert errors == []
    check = make(path)
    assert check.schema_version("app") == 2 and [m.version for m in check.applied_migrations()] == [
        1,
        2,
    ]


def test_a_migration_another_process_applied_with_other_contents_is_still_refused(tmp_path):
    path = str(tmp_path / "shared.sqlite3")
    first, second = make(path), make(path)
    first.register_migrations("app", [Migration(1, "create", "CREATE TABLE t (a INTEGER);")])
    with pytest.raises(MigrationError, match="edited after it was applied"):
        second.register_migrations("app", [Migration(1, "create", "CREATE TABLE t (b TEXT);")])


def test_a_migration_that_another_process_applied_in_the_meantime_is_skipped_not_repeated(tmp_path):
    """The race, made certain: ``second`` decided the migration was pending *before* ``first``
    applied it, and only now gets to apply it."""
    path = str(tmp_path / "shared.sqlite3")
    first, second = make(path), make(path)
    first.register_migrations("app", [CREATE])
    assert second._apply("app", CREATE) is None  # before the fix: "table t already exists"
    assert [m.version for m in second.applied_migrations()] == [1]
