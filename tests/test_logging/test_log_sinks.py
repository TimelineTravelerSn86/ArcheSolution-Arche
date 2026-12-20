import threading
import time

from arche.logging import (
    HashedNameStrategy,
    Level,
    Logger,
    LogRecord,
    MemorySink,
    QueuedSink,
    RotatingFileSink,
    SqliteSink,
    create_logger,
)


def rec(message="m", level=Level.INFO, logger="arche", ts=1.0, **fields):
    return LogRecord(timestamp=ts, level=level, logger=logger, message=message, fields=fields)


def test_file_sink_rotates_and_respects_max_files(tmp_path):
    sink = RotatingFileSink(tmp_path, "app.log", max_bytes=200, max_files=3)
    for i in range(60):
        sink.emit(rec(f"message number {i}"))
    sink.close()
    names = sorted(p.name for p in tmp_path.iterdir())
    assert names == ["app.log", "app.log.1", "app.log.2"]
    assert all(p.stat().st_size <= 400 for p in tmp_path.iterdir())
    assert "message number 59" in (tmp_path / "app.log").read_text()


def test_file_sink_single_file_truncates_instead_of_rotating(tmp_path):
    sink = RotatingFileSink(tmp_path, "app.log", max_bytes=100, max_files=1)
    for i in range(20):
        sink.emit(rec(f"message number {i}"))
    sink.close()
    assert [p.name for p in tmp_path.iterdir()] == ["app.log"]


def test_hashed_names_are_unique_per_run_and_pruned_across_runs(tmp_path):
    for _ in range(6):
        sink = RotatingFileSink(tmp_path, "app.log", max_files=3, naming=HashedNameStrategy())
        sink.emit(rec())
        sink.close()
        time.sleep(0.01)
    files = list(tmp_path.iterdir())
    assert len(files) == 3
    assert all(len(p.name) == 32 + len("app.log") and p.name.endswith("app.log") for p in files)


def test_sqlite_sink_query_and_retention(tmp_path):
    sink = SqliteSink(tmp_path / "logs.db", max_rows=5, prune_every=1)
    sink.emit(rec("a", Level.DEBUG, "arche.db", ts=1.0, k="v"))
    sink.emit(rec("b", Level.ERROR, "arche.web", ts=2.0))
    sink.emit(rec("c", Level.ERROR, "arche_other", ts=3.0))
    assert [r.message for r in sink.query(min_level="ERROR")] == ["c", "b"]
    assert [r.message for r in sink.query(logger="arche")] == ["b", "a"]  # not arche_other
    assert [r.message for r in sink.query(since=2.0, until=2.5)] == ["b"]
    assert dict(sink.query(logger="arche.db")[0].fields) == {"k": "v"}
    for i in range(20):
        sink.emit(rec(f"x{i}"))
    assert sink.count() == 5
    assert sink.query(limit=1)[0].message == "x19"
    sink.close()


def test_queued_sink_delivers_everything_after_flush():
    inner = MemorySink(maxlen=None)
    queued = QueuedSink(inner, maxsize=1000)
    log = Logger("arche", sinks=[queued])
    for i in range(200):
        log.info("n%d", i)
    log.flush()
    assert len(inner) == 200
    log.close()


def test_queued_sink_drops_and_counts_when_full():
    gate = threading.Event()
    inner = MemorySink(maxlen=None)

    class Slow:
        def emit(self, record):
            gate.wait(timeout=5)
            inner.emit(record)

        def flush(self):
            inner.flush()

        def close(self):
            inner.close()

    queued = QueuedSink(Slow(), maxsize=1)
    for i in range(10):
        queued.emit(rec(f"n{i}"))
    assert queued.dropped >= 8
    gate.set()
    queued.flush()
    assert len(inner) + queued.dropped == 10
    queued.close()


def test_factory_builds_file_and_sqlite_sinks_from_settings(tmp_path):
    from types import SimpleNamespace

    settings = SimpleNamespace(
        log_console=False,
        log_to_file=True,
        log_dir=str(tmp_path),
        log_to_sqlite=True,
        log_sqlite_path=str(tmp_path / "logs.db"),
        log_use_queue=True,
        log_format="json",
    )
    log = create_logger(settings, name="app")
    log.info("hello", answer=42)
    log.flush()
    text = (tmp_path / "app.log").read_text()
    assert '"message":"hello"' in text and '"answer":42' in text
    sqlite_sink = next(
        s.inner for s in log.sinks if isinstance(getattr(s, "inner", None), SqliteSink)
    )
    assert sqlite_sink.query()[0].message == "hello"
    log.close()
