import io
from types import SimpleNamespace

import pytest

from arche.logging import (
    ConsoleSink,
    Level,
    LevelFilter,
    Logger,
    LoggerProtocol,
    ManualClock,
    MemorySink,
    NameFilter,
    SamplingFilter,
    log_context,
)


def make(**settings):
    sink = MemorySink()
    log = Logger(
        "arche",
        SimpleNamespace(**settings) if settings else None,
        sinks=[sink],
        clock=ManualClock(100.0, 1.0),
    )
    return log, sink


def test_satisfies_the_consumer_protocol():
    log, _ = make()
    assert isinstance(log, LoggerProtocol)


def test_level_threshold_and_dynamic_change():
    source = SimpleNamespace(log_level="WARNING")
    sink = MemorySink()
    log = Logger("arche", source, sinks=[sink])
    log.info("hidden")
    log.warning("shown")
    source.log_level = "DEBUG"  # settings are read live
    log.debug("now shown")
    assert sink.messages() == ["shown", "now shown"]


def test_structured_fields_bind_child_and_printf_args():
    log, sink = make(log_level="TRACE")
    db = log.child("db").bind(request_id="r1")
    db.info("query %s took %d ms", "select", 12, table="users")
    (record,) = sink.records
    assert record.logger == "arche.db"
    assert record.message == "query select took 12 ms"
    assert dict(record.fields) == {"request_id": "r1", "table": "users"}
    assert record.timestamp == 100.0


def test_bad_format_args_never_raise():
    log, sink = make()
    log.info("no placeholders", 1, 2)
    assert "no placeholders" in sink.messages()[0]


def test_ambient_context_is_merged_and_scoped():
    log, sink = make()
    with log_context(trace_id="t1"):
        log.info("inside", extra=1)
    log.info("outside")
    inside, outside = sink.records
    assert dict(inside.fields) == {"trace_id": "t1", "extra": 1}
    assert dict(outside.fields) == {}


def test_exception_traceback_is_captured():
    log, sink = make()
    try:
        raise ValueError("boom")
    except ValueError:
        log.exception("failed")
    (record,) = sink.records
    assert record.level is Level.ERROR
    assert record.exception and "ValueError: boom" in record.exception


def test_caller_capture_points_at_the_call_site():
    log, sink = make(log_capture_caller="true")
    log.info("where")
    (record,) = sink.records
    assert record.caller and record.caller.function == "test_caller_capture_points_at_the_call_site"


def test_a_failing_sink_does_not_break_logging_or_other_sinks():
    class Broken:
        def emit(self, record):
            raise RuntimeError("nope")

        def flush(self):
            pass

        def close(self):
            pass

    good = MemorySink()
    log = Logger("arche", sinks=[Broken(), good])
    log.info("still delivered")
    assert good.messages() == ["still delivered"]


def test_logger_level_filters_and_per_sink_settings():
    log, sink = make()
    only_db = MemorySink(filters=[NameFilter("arche.db")])
    errors = MemorySink(level=Level.ERROR)
    log.add_sink(only_db)
    log.add_sink(errors)
    log.child("db").info("a")
    log.child("web").error("b")
    assert only_db.messages() == ["a"]
    assert errors.messages() == ["b"]
    log.add_filter(LevelFilter(Level.WARNING))
    log.info("dropped globally")
    assert "dropped globally" not in sink.messages()


def test_sampling_keeps_one_in_n_but_never_drops_warnings():
    log, sink = make(log_level="DEBUG")
    log.add_filter(SamplingFilter(every=3))
    for i in range(6):
        log.info("n%d", i)
    log.error("kept")
    assert sink.messages() == ["n0", "n3", "kept"]


def test_console_output_text_and_json_and_close():
    buffer = io.StringIO()
    log = Logger("arche", sinks=[ConsoleSink(buffer, color=False)], clock=ManualClock(0.0))
    with log:
        log.info("hello world", user="ada lovelace", n=1)
    line = buffer.getvalue().strip()
    assert line == '1970-01-01T00:00:00.000Z INFO     arche hello world user="ada lovelace" n=1'


def test_unknown_level_is_rejected():
    log, _ = make()
    with pytest.raises(ValueError):
        log.log("loud", "x")
