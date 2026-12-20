"""The framework-free request middleware, driven by a hand-rolled ASGI harness."""

import asyncio

import pytest

from arche.hosts.asgi import RequestContextMiddleware, accept_request_id
from arche.logging import Logger, MemorySink


def make_logger():
    sink = MemorySink()
    return Logger("http", sinks=[sink]), sink


def request(app, *, path="/", method="GET", headers=(), scope_type="http"):
    """Call an ASGI app once; returns (messages sent, scope)."""
    sent = []
    scope = {"type": scope_type, "method": method, "path": path, "headers": list(headers)}

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    asyncio.run(app(scope, receive, send))
    return sent, scope


async def ok_app(scope, receive, send):
    await send(
        {
            "type": "http.response.start",
            "status": 200,
            "headers": [(b"content-type", b"text/plain")],
        }
    )
    await send({"type": "http.response.body", "body": b"hi"})


def status_app(status):
    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": status, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    return app


def header(sent, name=b"x-request-id"):
    start = next(m for m in sent if m["type"] == "http.response.start")
    values = [v for k, v in start["headers"] if k == name]
    return values[0].decode() if values else None


# -- request ids ------------------------------------------------------------------------
def test_every_request_gets_an_id_that_comes_back_in_a_header_and_in_the_scope():
    middleware = RequestContextMiddleware(ok_app, new_id=lambda: "generated-1")
    sent, scope = request(middleware)
    assert header(sent) == "generated-1" and scope["state"]["request_id"] == "generated-1"
    assert (b"content-type", b"text/plain") in sent[0]["headers"]  # existing headers survive
    assert sent[1]["body"] == b"hi"  # the body is untouched


def test_a_plain_client_supplied_id_is_kept_so_traces_can_be_joined_across_services():
    sent, _ = request(RequestContextMiddleware(ok_app), headers=[(b"x-request-id", b"abc-123_X.9")])
    assert header(sent) == "abc-123_X.9"


@pytest.mark.parametrize(
    "bad", [b"has space", b"new\nline", b"x" * 129, b"", b"tab\there", b"\xff\xfe"]
)
def test_an_unsafe_client_id_is_replaced_not_echoed(bad):
    middleware = RequestContextMiddleware(ok_app, new_id=lambda: "fresh")
    sent, _ = request(middleware, headers=[(b"x-request-id", bad)])
    assert header(sent) == "fresh"


def test_accept_request_id_rules():
    assert accept_request_id("a" * 128) == "a" * 128
    assert accept_request_id(None) is None and accept_request_id("a" * 129) is None
    assert accept_request_id("ok-1.2_3") == "ok-1.2_3" and accept_request_id("no/slash") is None


def test_the_header_name_is_configurable():
    middleware = RequestContextMiddleware(ok_app, header="X-Correlation-ID", new_id=lambda: "c1")
    sent, _ = request(middleware, headers=[(b"x-correlation-id", b"from-client")])
    assert header(sent, b"x-correlation-id") == "from-client" and header(sent) is None


def test_other_scope_types_are_passed_through_completely_untouched():
    seen = []

    async def app(scope, receive, send):
        seen.append((scope["type"], "state" in scope, send))

    middleware = RequestContextMiddleware(app, new_id=lambda: "must-not-appear")
    sent_by_kind = {}
    for kind in ("lifespan", "websocket"):
        scope = {"type": kind, "headers": [], "path": "/"}

        async def receive():
            return {}

        async def send(message):
            sent_by_kind.setdefault(kind, []).append(message)

        asyncio.run(middleware(scope, receive, send))
        assert seen[-1][0] == kind and seen[-1][1] is False  # no request state invented
        assert seen[-1][2] is send  # the very same send: no header-adding wrapper


# -- logging ----------------------------------------------------------------------------
def test_log_lines_written_while_handling_a_request_carry_its_id_and_nothing_leaks_after():
    log, sink = make_logger()

    async def app(scope, receive, send):
        log.info("inside the handler")
        await ok_app(scope, receive, send)

    request(RequestContextMiddleware(app, log=lambda: log, new_id=lambda: "r-1"))
    log.info("after the request")
    by_message = {r.message: r.fields for r in sink.records}
    assert by_message["inside the handler"]["request_id"] == "r-1"
    assert by_message["request"]["request_id"] == "r-1"  # the access line too
    assert "request_id" not in by_message["after the request"]


def test_the_access_line_has_method_path_status_and_timing():
    log, sink = make_logger()
    request(
        RequestContextMiddleware(status_app(404), log=lambda: log), path="/api/x", method="POST"
    )
    (record,) = sink.records
    assert record.message == "request" and record.fields["status"] == 404
    assert (record.fields["method"], record.fields["path"]) == ("POST", "/api/x")
    assert record.fields["duration_ms"] >= 0


def test_server_errors_log_at_warning_and_everything_else_at_info():
    log, sink = make_logger()
    request(RequestContextMiddleware(status_app(503), log=lambda: log))
    request(RequestContextMiddleware(status_app(200), log=lambda: log))
    assert [(r.level.name, r.fields["status"]) for r in sink.records] == [
        ("WARNING", 503),
        ("INFO", 200),
    ]


def test_an_exception_is_logged_with_its_traceback_and_still_propagates():
    log, sink = make_logger()

    async def boom(scope, receive, send):
        raise RuntimeError("handler bug")

    with pytest.raises(RuntimeError, match="handler bug"):
        request(
            RequestContextMiddleware(boom, log=lambda: log, new_id=lambda: "r-9"), path="/crash"
        )
    (record,) = sink.records
    assert record.message == "request failed" and record.level.name == "ERROR"
    assert record.fields["request_id"] == "r-9" and record.fields["path"] == "/crash"
    assert record.exception and "RuntimeError: handler bug" in record.exception  # traceback kept


def test_access_logging_can_be_switched_off_without_losing_ids_or_error_logs():
    log, sink = make_logger()
    sent, _ = request(
        RequestContextMiddleware(ok_app, log=lambda: log, access_log=False, new_id=lambda: "q")
    )
    assert sink.records == [] and header(sent) == "q"

    async def boom(scope, receive, send):
        raise ValueError("x")

    with pytest.raises(ValueError):
        request(RequestContextMiddleware(boom, log=lambda: log, access_log=False))
    assert [r.message for r in sink.records] == ["request failed"]


def test_slow_requests_are_flagged_with_the_limit():
    log, sink = make_logger()

    async def slow(scope, receive, send):
        await asyncio.sleep(0.03)
        await ok_app(scope, receive, send)

    request(RequestContextMiddleware(slow, log=lambda: log, slow_seconds=0.01))
    assert [r.message for r in sink.records] == ["request", "slow request"]
    assert sink.records[1].fields["limit_seconds"] == 0.01


def test_a_logger_that_appears_after_start_up_is_picked_up_per_request():
    log, sink = make_logger()
    holder = {"log": None}
    middleware = RequestContextMiddleware(ok_app, log=lambda: holder["log"])
    request(middleware)  # no logger yet: must not fail
    holder["log"] = log
    request(middleware)
    assert len(sink.records) == 1


def test_without_any_logger_the_middleware_still_works():
    sent, _ = request(RequestContextMiddleware(ok_app, new_id=lambda: "solo"))
    assert header(sent) == "solo"


def test_concurrent_requests_never_see_each_others_ids():
    log, sink = make_logger()

    async def app(scope, receive, send):
        await asyncio.sleep(0.01 if scope["path"] == "/slow" else 0)
        log.info("work", path=scope["path"])
        await ok_app(scope, receive, send)

    middleware = RequestContextMiddleware(app, log=lambda: log)

    async def drive():
        async def one(path, rid):
            async def receive():
                return {"type": "http.request"}

            async def send(message):
                pass

            scope = {
                "type": "http",
                "method": "GET",
                "path": path,
                "headers": [(b"x-request-id", rid)],
            }
            await middleware(scope, receive, send)

        await asyncio.gather(one("/slow", b"id-slow"), one("/fast", b"id-fast"))

    asyncio.run(drive())
    work = {r.fields["path"]: r.fields["request_id"] for r in sink.records if r.message == "work"}
    assert work == {"/slow": "id-slow", "/fast": "id-fast"}
