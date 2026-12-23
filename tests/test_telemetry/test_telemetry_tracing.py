"""Spans, trace context, the OTLP payload and the exporter."""

import asyncio

import pytest

from arche.logging import current_context
from arche.telemetry import (
    NullSpan,
    OtlpExporter,
    SpanContext,
    SpanData,
    TelemetryConfig,
    TelemetryService,
    otlp_payload,
    parse_traceparent,
)
from arche.telemetry.tracing import parse_headers, traces_url

TRACE = "0af7651916cd43dd8448eb211c80319c"
SPAN = "b7ad6b7169203331"


def service(**settings):
    from types import SimpleNamespace

    return TelemetryService(TelemetryConfig(SimpleNamespace(**settings)))


class Collect:
    def __init__(self):
        self.spans = []

    def emit(self, span):
        self.spans.append(span)


def with_sink(**settings):
    svc = service(**settings)
    sink = Collect()
    svc.add_sink(sink)
    return svc, sink


# -- the traceparent header -------------------------------------------------------------------
def test_a_valid_traceparent_is_understood_and_written_back_identically():
    context = parse_traceparent(f"00-{TRACE}-{SPAN}-01")
    assert context == SpanContext(TRACE, SPAN, True)
    assert context.traceparent() == f"00-{TRACE}-{SPAN}-01"
    assert parse_traceparent(f"00-{TRACE}-{SPAN}-00").sampled is False


@pytest.mark.parametrize(
    "bad",
    [
        None,
        "",
        "garbage",
        f"00-{TRACE}-{SPAN}",  # a field missing
        f"00-{TRACE}-{SPAN}-01-extra",  # version 00 has exactly four fields
        f"ff-{TRACE}-{SPAN}-01",  # version ff is invalid
        f"00-{'0' * 32}-{SPAN}-01",  # an all-zero trace id
        f"00-{TRACE}-{'0' * 16}-01",  # an all-zero span id
        f"00-{TRACE[:-1]}-{SPAN}-01",  # too short
        f"00-{TRACE.upper()}-{SPAN}-01",  # the spec wants lower case
        f"00-{TRACE}-{SPAN}-0g",
    ],
)
def test_a_malformed_traceparent_means_start_a_new_trace_and_never_raises(bad):
    assert parse_traceparent(bad) is None


def test_a_later_version_with_more_fields_is_accepted_as_far_as_it_is_understood():
    assert parse_traceparent(f"01-{TRACE}-{SPAN}-01-more-fields").trace_id == TRACE


# -- spans: Propositions 12.4 and 12.5 ---------------------------------------------------------------
def test_a_span_inside_a_span_is_its_child_in_the_same_trace_and_inside_it_in_time():
    svc, sink = with_sink()
    with svc.span("outer", kind="server") as outer, svc.span("inner", answer=42) as inner:
        assert svc.current() == inner.context
    first, second = sink.spans  # the inner one ends first
    assert (first.name, second.name) == ("inner", "outer")
    assert first.trace_id == second.trace_id == outer.context.trace_id
    assert first.parent_id == second.span_id and second.parent_id is None
    assert second.start_ns <= first.start_ns <= first.end_ns <= second.end_ns
    assert first.attributes == {"answer": 42} and second.kind == "server"
    assert svc.current() is None  # and nothing is left open afterwards


def test_a_span_continues_a_remote_trace_and_follows_its_sampling_decision():
    svc, sink = with_sink(telemetry_trace_sample=0.0)  # we would sample nothing ourselves...
    remote = parse_traceparent(f"00-{TRACE}-{SPAN}-01")  # ...but the caller sampled this one
    with svc.span("handler", kind="server", parent=remote) as span:
        assert span.context.trace_id == TRACE and span.context.sampled
    (recorded,) = sink.spans
    assert recorded.trace_id == TRACE and recorded.parent_id == SPAN


def test_an_unsampled_span_carries_the_ids_but_is_not_recorded():
    svc, sink = with_sink(telemetry_trace_sample=0.0)
    with svc.span("root") as root, svc.span("child") as child:
        assert child.context.trace_id == root.context.trace_id  # Proposition 12.5
        assert root.traceparent().endswith("-00") and not root.recording
        assert svc.current() == child.context
    assert sink.spans == []
    status = svc.status()
    assert status.spans_unsampled == 2 and status.spans_recorded == 0


def test_the_sampling_ratio_decides_new_traces_only():
    draws = iter([0.1, 0.6, 0.4, 0.9])
    svc = TelemetryService(
        TelemetryConfig(__import__("types").SimpleNamespace(telemetry_trace_sample=0.5)),
        random_source=lambda: next(draws),
    )
    sink = Collect()
    svc.add_sink(sink)
    for _ in range(4):
        with svc.span("r"):
            pass
    assert [s.name for s in sink.spans] == ["r", "r"]  # 0.1 and 0.4 are below 0.5


def test_a_span_that_fails_is_marked_and_the_error_still_propagates():
    svc, sink = with_sink()
    with pytest.raises(KeyError), svc.span("work"):
        raise KeyError("missing")
    (span,) = sink.spans
    assert span.status == "error" and "KeyError" in span.status_message
    assert span.attributes["exception.type"] == "KeyError"


def test_being_cancelled_is_not_a_failure_of_the_span():
    svc, sink = with_sink()

    async def work():
        async with svc.span("waiting"):
            await asyncio.sleep(30)

    async def main():
        task = asyncio.ensure_future(work())
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main())
    (span,) = sink.spans
    assert span.status == "unset" and span.attributes["cancelled"] is True


def test_spans_work_across_awaits_and_each_task_has_its_own_current_span():
    svc, sink = with_sink()
    seen = {}

    async def job(name):
        async with svc.span(name):
            await asyncio.sleep(0.01)
            seen[name] = svc.current().span_id

    async def main():
        async with svc.span("root"):
            await asyncio.gather(job("a"), job("b"))

    asyncio.run(main())
    spans = {s.name: s for s in sink.spans}
    assert spans["a"].parent_id == spans["b"].parent_id == spans["root"].span_id
    assert seen["a"] == spans["a"].span_id and seen["b"] == spans["b"].span_id


def test_the_ids_of_the_open_span_are_on_every_log_record_written_inside_it():
    svc, _ = with_sink()
    assert "trace_id" not in current_context()
    with svc.span("work") as span:
        assert current_context()["trace_id"] == span.context.trace_id
        assert current_context()["span_id"] == span.context.span_id
    assert "trace_id" not in current_context()


def test_attributes_can_be_added_while_the_span_is_open_and_none_is_ignored():
    svc, sink = with_sink()
    with svc.span("work", skipped=None) as span:
        span.set(rows=3, nothing=None)
        span.name = "renamed"
    (data,) = sink.spans
    assert data.name == "renamed" and data.attributes == {"rows": 3}


def test_switched_off_a_span_is_a_placeholder_that_records_nothing():
    svc, sink = with_sink(telemetry_enabled=False)
    with svc.span("work") as span:
        span.set(a=1)
        span.fail("x")
    assert isinstance(span, NullSpan) and sink.spans == [] and svc.current() is None


def test_a_sink_that_raises_costs_a_log_line_not_the_request():
    svc = service()

    class Broken:
        def emit(self, span):
            raise RuntimeError("sink is down")

    svc.add_sink(Broken())
    with svc.span("work"):
        pass
    assert svc.status().spans_recorded == 1


# -- the OTLP payload -------------------------------------------------------------------------------
def a_span(**more):
    base = {
        "name": "GET /x",
        "kind": "server",
        "trace_id": TRACE,
        "span_id": SPAN,
        "parent_id": None,
        "start_ns": 1_700_000_000_000_000_000,
        "end_ns": 1_700_000_000_250_000_000,
        "attributes": {"http.status_code": 200, "ok": True, "ratio": 0.5, "route": "/x"},
    }
    return SpanData(**{**base, **more})


def test_the_payload_has_the_shape_an_otlp_collector_reads():
    body = otlp_payload(
        [a_span(), a_span(parent_id="1" * 16, status="error", status_message="boom")],
        service="svc",
        version="9",
    )
    (resource,) = body["resourceSpans"]
    assert {"key": "service.name", "value": {"stringValue": "svc"}} in resource["resource"][
        "attributes"
    ]
    (scope,) = resource["scopeSpans"]
    root, child = scope["spans"]
    assert root["traceId"] == TRACE and root["spanId"] == SPAN and "parentSpanId" not in root
    assert child["parentSpanId"] == "1" * 16
    assert root["kind"] == 2  # server
    assert root["startTimeUnixNano"] == "1700000000000000000"  # nanoseconds, as a string
    assert root["endTimeUnixNano"] == "1700000000250000000"
    assert root["status"] == {"code": 0} and child["status"] == {"code": 2, "message": "boom"}
    attributes = {a["key"]: a["value"] for a in root["attributes"]}
    assert attributes == {
        "http.status_code": {"intValue": "200"},  # 64-bit integers are strings in OTLP/JSON
        "ok": {"boolValue": True},
        "ratio": {"doubleValue": 0.5},
        "route": {"stringValue": "/x"},
    }


def test_the_endpoint_and_headers_are_read_forgivingly():
    for given in ("http://c:4318", "http://c:4318/", "http://c:4318/v1/traces"):
        assert traces_url(given) == "http://c:4318/v1/traces"
    assert parse_headers("authorization=Bearer abc, x-team = blue ,broken,=nope") == {
        "authorization": "Bearer abc",
        "x-team": "blue",
    }


# -- the exporter: Proposition 12.6 ---------------------------------------------------------------------
def exporter(post, **options):
    settings = {"endpoint": "http://c:4318", "headers": "a=b", "queue": 3, **options}
    return OtlpExporter(
        endpoint=lambda: settings["endpoint"],
        headers=lambda: settings["headers"],
        service=lambda: "svc",
        version="1",
        queue_size=lambda: settings["queue"],
        interval=lambda: 0.01,
        post=post,
        batch=2,
    )


def test_spans_are_sent_in_batches_to_the_traces_url_with_the_configured_headers():
    sent = []

    async def post(url, body, headers):
        sent.append((url, len(body["resourceSpans"][0]["scopeSpans"][0]["spans"]), headers))

    sink = exporter(post, queue=10)
    for _ in range(5):
        sink.emit(a_span())
    asyncio.run(sink.flush())
    assert sent == [("http://c:4318/v1/traces", 2, {"a": "b"})] * 2 + [
        ("http://c:4318/v1/traces", 1, {"a": "b"})
    ]
    assert sink.exported == 5 and sink.dropped == 0 and sink.last_error is None


def test_emitting_never_waits_and_a_full_queue_drops_the_oldest():
    sink = exporter(post=None, queue=3)
    for number in range(5):
        sink.emit(a_span(name=f"s{number}"))
    assert [s.name for s in sink._queue] == ["s2", "s3", "s4"] and sink.dropped == 2


def test_nothing_is_queued_when_no_collector_is_configured():
    sink = exporter(post=None, endpoint="")
    sink.emit(a_span())
    assert len(sink._queue) == 0 and not sink.configured


def test_a_failing_collector_loses_that_batch_records_why_and_does_not_raise():
    async def post(url, body, headers):
        raise ConnectionError("collector is down")

    sink = exporter(post, queue=10)
    sink.emit(a_span())
    sink.emit(a_span())
    asyncio.run(sink.flush())
    assert sink.exported == 0 and sink.failures == 1 and sink.dropped == 2
    assert sink.last_error == "ConnectionError: collector is down"


def test_a_later_success_clears_the_error():
    calls = []

    async def post(url, body, headers):
        calls.append(1)
        if len(calls) == 1:
            raise OSError("flaky")

    sink = exporter(post, queue=10)
    sink.emit(a_span())
    asyncio.run(sink.flush())
    assert sink.last_error is not None
    sink.emit(a_span())
    asyncio.run(sink.flush())
    assert sink.last_error is None and sink.exported == 1


def test_the_background_task_sends_on_its_own_and_stops_with_a_final_flush():
    sent = []

    async def post(url, body, headers):
        sent.append(url)

    async def main():
        sink = exporter(post, queue=10)
        sink.start()
        sink.emit(a_span())
        await asyncio.sleep(0.1)  # the interval is 10 ms
        first = len(sent)
        sink.emit(a_span())
        await sink.stop()  # what is still queued goes out before it stops
        return first, len(sent)

    first, final = asyncio.run(main())
    assert first == 1 and final == 2


# -- an application's lifecycle may be entered on more than one event loop --------------------
def test_the_exporter_can_be_stopped_from_another_loop_than_it_was_started_on():
    """Starlette's test client runs each ``with TestClient(app)`` on a loop of its own, so a second
    one stops what the first started. A task cannot be awaited from a different loop."""

    async def post(url, body, headers):
        return None

    sink = exporter(post, queue=10)
    first = asyncio.new_event_loop()
    try:

        async def begin():
            sink.start()
            first_task = sink._task
            sink.start()  # entering again on the same loop keeps the one that runs
            assert sink._task is first_task

        first.run_until_complete(begin())
        task = sink._task
        sink.emit(a_span())
        asyncio.run(sink.stop())  # another loop: must neither raise nor hang
        assert sink._task is None and sink.exported == 1  # what was queued still went out
        first.run_until_complete(asyncio.sleep(0.05))  # the owning loop gets to act on the cancel
        assert task.cancelled() or task.done()
    finally:
        first.close()


def test_a_second_start_on_another_loop_keeps_the_running_sender_and_a_dead_loops_is_replaced():
    async def post(url, body, headers):
        return None

    sink = exporter(post)
    first = asyncio.new_event_loop()

    async def begin():
        sink.start()

    first.run_until_complete(begin())
    original = sink._task
    asyncio.run(begin())  # a different, running loop: the sender that exists is kept
    assert sink._task is original
    first.close()  # its loop is gone: the next start makes a new sender

    async def again():
        sink.start()
        replacement = sink._task
        await sink.stop()
        return replacement

    assert asyncio.run(again()) is not original
