"""The ASGI middleware: spans, request metrics, the metrics endpoint. No web framework needed."""

import asyncio
from types import SimpleNamespace

import pytest

from arche.telemetry import (
    TelemetryConfig,
    TelemetryMiddleware,
    TelemetryService,
    parse_traceparent,
    route_template,
)
from arche.telemetry.middleware import METHODS

TRACE = "0af7651916cd43dd8448eb211c80319c"
SPAN = "b7ad6b7169203331"


class Collect:
    def __init__(self):
        self.spans = []

    def emit(self, span):
        self.spans.append(span)


def telemetry(**settings):
    svc = TelemetryService(TelemetryConfig(SimpleNamespace(**settings)))
    sink = Collect()
    svc.add_sink(sink)
    return svc, sink


def app_that(status=200, route=None, boom=None, during=None):
    async def app(scope, receive, send):
        if route is not None:
            scope["route"] = SimpleNamespace(path_format=route)  # as Starlette's router does
        if during is not None:
            during()
        if boom is not None:
            raise boom
        await send({"type": "http.response.start", "status": status, "headers": [(b"x-app", b"1")]})
        await send({"type": "http.response.body", "body": b"hello"})

    return app


async def call(middleware, path="/x", method="GET", headers=()):
    scope = {"type": "http", "method": method, "path": path, "headers": list(headers)}
    sent = []

    async def receive():
        return {"type": "http.request", "body": b""}

    async def send(message):
        sent.append(message)

    await middleware(scope, receive, send)
    start = next(m for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return start["status"], dict(start["headers"]), body, scope


def wrap(svc, app, **options):
    return TelemetryMiddleware(app, telemetry=lambda: svc, **options)


def run(middleware, **kwargs):
    return asyncio.run(call(middleware, **kwargs))


def count(svc, text_part):
    return [line for line in asyncio.run(svc.scrape()).splitlines() if text_part in line]


# -- requests are counted by route template ----------------------------------------------------------
def test_a_request_is_counted_timed_and_the_answer_is_untouched():
    svc, _ = telemetry()
    status, headers, body, _ = run(
        wrap(svc, app_that(route="/notebooks/{notebook_id}")), path="/notebooks/abc123"
    )
    assert (status, body, headers[b"x-app"]) == (200, b"hello", b"1")
    assert count(
        svc,
        'arche_http_requests_total{method="GET",route="/notebooks/{notebook_id}",status="200"} 1',
    )
    assert count(
        svc,
        'arche_http_request_duration_seconds_count{method="GET",route="/notebooks/{notebook_id}"} 1',
    )
    assert count(svc, "arche_http_requests_in_flight 0")


def test_the_raw_path_never_becomes_a_label_Proposition_12_7():
    svc, _ = telemetry()
    middleware = wrap(svc, app_that(status=404))  # no route matched, as for a scanner
    for path in ("/wp-admin", "/.env", "/a/b/c/d"):
        run(middleware, path=path)
    lines = count(svc, "arche_http_requests_total{")
    assert lines == ['arche_http_requests_total{method="GET",route="unmatched",status="404"} 3']


def test_an_odd_method_is_one_label_value_not_a_new_one_each():
    svc, _ = telemetry()
    middleware = wrap(svc, app_that())
    for method in ("PURGE", "BREW", "XYZ"):
        run(middleware, method=method)
    assert count(svc, 'method="OTHER"') and not count(svc, 'method="PURGE"')
    assert {"GET", "POST", "DELETE"} <= METHODS


def test_route_template_prefers_the_declared_path_and_defaults_to_unmatched():
    assert (
        route_template({"route": SimpleNamespace(path_format="/a/{id}", path="/a/{id:str}")})
        == "/a/{id}"
    )
    assert route_template({"route": SimpleNamespace(path="/b")}) == "/b"
    assert route_template({}) == route_template({"route": object()}) == "unmatched"


def test_a_crash_is_counted_as_a_500_and_still_raised():
    svc, sink = telemetry()
    middleware = wrap(svc, app_that(boom=RuntimeError("bug"), route="/x"))
    with pytest.raises(RuntimeError, match="bug"):
        run(middleware)
    assert count(svc, 'route="/x",status="500"} 1') and count(
        svc, "arche_http_requests_in_flight 0"
    )
    (span,) = sink.spans
    assert span.status == "error" and span.attributes["http.status_code"] == 500


# -- the server span -------------------------------------------------------------------------------------
def test_every_request_runs_inside_a_server_span_named_after_its_route():
    svc, sink = telemetry()
    run(wrap(svc, app_that(status=201, route="/runs/{id}")), method="POST", path="/runs/7")
    (span,) = sink.spans
    assert span.name == "POST /runs/{id}" and span.kind == "server" and span.parent_id is None
    assert (
        span.attributes["http.method"] == "POST" and span.attributes["http.route"] == "/runs/{id}"
    )
    assert span.attributes["http.status_code"] == 201 and span.status == "unset"


def test_a_server_error_marks_the_span_and_a_client_error_does_not():
    svc, sink = telemetry()
    run(wrap(svc, app_that(status=404)))
    run(wrap(svc, app_that(status=503)))
    assert [s.status for s in sink.spans] == ["unset", "error"]
    assert sink.spans[1].status_message == "HTTP 503"


def test_the_callers_trace_is_continued_and_the_answer_names_the_trace_it_belongs_to():
    svc, sink = telemetry()
    _, headers, _, _ = run(
        wrap(svc, app_that()), headers=[(b"traceparent", f"00-{TRACE}-{SPAN}-01".encode())]
    )
    (span,) = sink.spans
    assert span.trace_id == TRACE and span.parent_id == SPAN
    reply = parse_traceparent(headers[b"traceparent"].decode())
    assert reply.trace_id == TRACE and reply.span_id == span.span_id and reply.sampled


def test_a_garbage_traceparent_starts_a_new_trace():
    svc, sink = telemetry()
    run(wrap(svc, app_that()), headers=[(b"traceparent", b"not-a-traceparent")])
    (span,) = sink.spans
    assert span.parent_id is None and len(span.trace_id) == 32


def test_what_the_request_does_is_a_child_of_its_span():
    svc, sink = telemetry()

    def work():
        with svc.span("inside the handler"):
            pass

    run(wrap(svc, app_that(during=work, route="/x")))
    inner, request = sink.spans
    assert inner.parent_id == request.span_id and inner.trace_id == request.trace_id


def test_the_request_id_set_by_the_request_middleware_is_recorded_on_the_span():
    svc, sink = telemetry()

    def stamp():
        pass

    async def app(scope, receive, send):
        scope["state"] = {"request_id": "req-9"}
        await app_that()(scope, receive, send)

    run(wrap(svc, app))
    assert sink.spans[0].attributes["request.id"] == "req-9"


def test_an_unsampled_trace_is_still_counted_and_still_gets_a_traceparent_back():
    svc, sink = telemetry(telemetry_trace_sample=0.0)
    _, headers, _, _ = run(wrap(svc, app_that(route="/x")))
    assert sink.spans == [] and count(svc, 'route="/x",status="200"} 1')
    assert headers[b"traceparent"].decode().endswith("-00")


# -- the metrics endpoint --------------------------------------------------------------------------------------
def test_the_metrics_path_is_answered_by_the_middleware_in_the_prometheus_format():
    svc, _ = telemetry()
    middleware = wrap(svc, app_that(route="/x"))
    run(middleware, path="/x")
    status, headers, body, _ = run(middleware, path="/metrics")
    text = body.decode()
    assert status == 200 and headers[b"content-type"].startswith(b"text/plain; version=0.0.4")
    assert int(headers[b"content-length"]) == len(body)
    assert 'arche_http_requests_total{method="GET",route="/x",status="200"} 1' in text
    assert "# TYPE arche_http_request_duration_seconds histogram" in text


def test_scraping_is_not_counted_as_traffic():
    svc, sink = telemetry()
    middleware = wrap(svc, app_that())
    for _ in range(3):
        run(middleware, path="/metrics")
    assert sink.spans == [] and not count(svc, "arche_http_requests_total{")


def test_head_gets_the_headers_and_post_gets_the_application():
    svc, _ = telemetry()
    middleware = wrap(svc, app_that(status=418))
    status, headers, body, _ = run(middleware, path="/metrics", method="HEAD")
    assert status == 200 and body == b"" and int(headers[b"content-length"]) > 0
    assert run(middleware, path="/metrics", method="POST")[0] == 418


def test_a_token_protects_the_endpoint_and_is_compared_safely():
    svc, _ = telemetry()
    middleware = wrap(svc, app_that(), token=lambda: "s3cret")
    status, headers, body, _ = run(middleware, path="/metrics")
    assert status == 401 and headers[b"www-authenticate"] == b"Bearer" and b"arche_" not in body
    wrong = run(middleware, path="/metrics", headers=[(b"authorization", b"Bearer nope")])
    assert wrong[0] == 401
    right = run(middleware, path="/metrics", headers=[(b"authorization", b"Bearer s3cret")])
    assert right[0] == 200 and b"arche_telemetry" in right[2]


def test_an_empty_path_turns_the_endpoint_off_and_switched_off_means_pass_through():
    svc, sink = telemetry()
    assert run(wrap(svc, app_that(status=404), path=lambda: ""), path="/metrics")[0] == 404
    assert run(wrap(svc, app_that(), enabled=lambda: False), path="/metrics")[0] == 200
    assert sink.spans == [] or all(s.name != "GET /metrics" for s in sink.spans)


def test_only_http_is_instrumented_and_a_missing_service_passes_through():
    svc, sink = telemetry()
    seen = []

    async def app(scope, receive, send):
        seen.append(scope["type"])

    async def go():
        await wrap(svc, app)({"type": "lifespan"}, None, None)
        await TelemetryMiddleware(app, telemetry=lambda: None)({"type": "http"}, None, None)

    asyncio.run(go())
    assert seen == ["lifespan", "http"] and sink.spans == []


def test_concurrent_requests_do_not_leak_spans_into_each_other():
    svc, sink = telemetry()

    async def slow(scope, receive, send):
        scope["route"] = SimpleNamespace(path_format=scope["path"])
        await asyncio.sleep(0.01)
        with svc.span("work of " + scope["path"]):
            await asyncio.sleep(0.01)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    middleware = wrap(svc, slow)

    async def main():
        await asyncio.gather(*(call(middleware, path=f"/p{n}") for n in range(5)))

    asyncio.run(main())
    by_name = {s.name: s for s in sink.spans}
    for n in range(5):
        assert by_name[f"work of /p{n}"].parent_id == by_name[f"GET /p{n}"].span_id


def test_a_route_inside_a_mounted_application_is_labelled_with_where_it_is_mounted():
    # Starlette: a sub-application mounted at /api declares "/runner"; clients call "/api/runner"
    scope = {"root_path": "/api", "route": SimpleNamespace(path_format="/runner")}
    assert route_template(scope) == "/api/runner"
    assert route_template({"root_path": "/api"}) == "unmatched"  # nothing matched: no prefix either
    assert route_template({"root_path": "", "route": SimpleNamespace(path="/x")}) == "/x"
