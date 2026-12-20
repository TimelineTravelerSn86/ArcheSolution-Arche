import contextlib
import io
import sys

from arche.logging import ConsoleSink, Logger


def log_to(sink, message="hello"):
    Logger("t", sinks=[sink]).info(message)


def test_without_an_explicit_stream_the_sink_follows_whatever_stderr_is_when_it_writes():
    first, second = io.StringIO(), io.StringIO()
    with contextlib.redirect_stderr(first):
        sink = ConsoleSink(color=False)  # built while stderr is `first` ...
    with contextlib.redirect_stderr(second):
        log_to(sink)  # ... but used while it is `second`
    assert first.getvalue() == "" and "hello" in second.getvalue()
    assert sink.stream is sys.stderr  # back to the real one now that nothing is redirected


def test_an_explicit_stream_is_kept_whatever_happens_to_stderr():
    mine, other = io.StringIO(), io.StringIO()
    sink = ConsoleSink(mine, color=False)
    with contextlib.redirect_stderr(other):
        log_to(sink)
    assert "hello" in mine.getvalue() and other.getvalue() == ""
    sink.stream = other  # still assignable
    log_to(sink, "again")
    assert "again" in other.getvalue()


def test_flushing_and_closing_after_the_stream_was_closed_is_silent():
    """The end-of-session noise: a logger closed (atexit) after pytest closed its capture.

    Uses a real file-like object: unlike ``io.StringIO``, those raise on flush once closed."""
    stream = io.TextIOWrapper(io.BytesIO(), write_through=True)
    sink = ConsoleSink(stream, color=False)
    logger = Logger("t", sinks=[sink])
    logger.info("while the stream was open")
    stream.close()
    reports = io.StringIO()
    with contextlib.redirect_stderr(reports):
        sink.flush()
        logger.close()
        logger.close()  # closing twice (an explicit close, then atexit) is fine too
    assert reports.getvalue() == ""


def test_a_stream_that_is_closed_while_in_use_is_still_reported_not_swallowed():
    stream = io.TextIOWrapper(io.BytesIO(), write_through=True)
    sink = ConsoleSink(stream, color=False)
    stream.close()
    reports = io.StringIO()
    with contextlib.redirect_stderr(reports):
        log_to(sink)  # the caller must not see an exception ...
    assert "ConsoleSink failed" in reports.getvalue()  # ... but the failure is not hidden
