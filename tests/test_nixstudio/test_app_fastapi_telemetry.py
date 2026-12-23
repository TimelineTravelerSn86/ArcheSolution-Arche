"""Metrics and traces through real FastAPI. Skipped unless fastapi and httpx are installed."""

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from auth_fakes import FakeProvider, providers_of
from fastapi.testclient import TestClient

from arche.settings import EnvSource, SettingsApi
from arche.telemetry import TelemetryProtocol, parse_traceparent
from nixstudio.app import build_engine, create_app
from nixstudio.auth import AuthApi

TRACE = "0af7651916cd43dd8448eb211c80319c"
SPAN = "b7ad6b7169203331"


class Collect:
    def __init__(self):
        self.spans = []

    def emit(self, span):
        self.spans.append(span)


def make_app(env=None):
    environ = {
        "ARCHE_LOG_CONSOLE": "false",
        "ARCHE_RUNNER_MODE": "simulated",
        "ARCHE_DB_PATH": ":memory:",
        **(env or {}),
    }
    auth = AuthApi(providers=providers_of(FakeProvider()))
    engine = build_engine(SettingsApi(sources=[EnvSource(environ=environ)]), auth=auth)
    return create_app(engine), engine


def open_mode(extra=None):
    return make_app({"ARCHE_AUTH_MODE": "open", **(extra or {})})


def test_the_metrics_are_served_in_the_prometheus_format_and_count_requests_by_route_template():
    app, _ = open_mode()
    with TestClient(app) as client:
        assert client.get("/api/runner").status_code == 200
        scrape = client.get("/metrics")
    assert scrape.status_code == 200
    assert scrape.headers["content-type"].startswith("text/plain; version=0.0.4")
    text = scrape.text
    assert 'arche_http_requests_total{method="GET",route="/api/runner",status="200"} 1' in text
    assert "# TYPE arche_http_request_duration_seconds histogram" in text
    assert 'arche_http_request_duration_seconds_count{method="GET",route="/api/runner"} 1' in text


def test_what_a_client_makes_up_never_becomes_a_label_and_a_scrape_is_not_traffic():
    app, _ = open_mode()
    with TestClient(app) as client:
        for path in ("/wp-admin", "/.env", "/api/notebooks/does-not-exist/x/y"):
            client.get(path)
        text = client.get("/metrics").text
        again = client.get("/metrics").text
    assert 'route="unmatched",status="404"} 3' in text
    assert "wp-admin" not in text and ".env" not in text and "does-not-exist" not in text
    assert 'route="/metrics"' not in again


def test_the_metrics_endpoint_can_be_protected_with_a_token():
    app, _ = open_mode({"ARCHE_TELEMETRY_METRICS_TOKEN": "s3cret"})
    with TestClient(app) as client:
        assert client.get("/metrics").status_code == 401
        assert client.get("/metrics", headers={"Authorization": "Bearer nope"}).status_code == 401
        ok = client.get("/metrics", headers={"Authorization": "Bearer s3cret"})
    assert ok.status_code == 200 and "arche_telemetry_dropped_series_total" in ok.text


def test_an_empty_path_switches_the_endpoint_off_and_so_does_enabled_false():
    for env in ({"ARCHE_TELEMETRY_METRICS_PATH": ""}, {"ARCHE_TELEMETRY_ENABLED": "false"}):
        app, _ = open_mode(env)
        with TestClient(app) as client:
            assert client.get("/metrics").status_code == 404
            assert client.get("/api/runner").status_code == 200  # nothing else changed


def test_the_health_of_every_component_is_a_gauge():
    app, _ = open_mode()
    with TestClient(app) as client:
        text = client.get("/metrics").text
    assert "arche_up 1" in text
    assert 'arche_component_up{component="nixstudio.runner"} 1' in text
    assert 'arche_component_degraded{component="nixstudio.runner"} 0' in text
    assert "nixstudio_runner_active 0" in text


def test_a_request_is_a_server_span_that_continues_the_callers_trace():
    app, engine = open_mode()
    with TestClient(app) as client:
        sink = Collect()
        engine.get(TelemetryProtocol).add_sink(sink)
        reply = client.get("/api/runner", headers={"traceparent": f"00-{TRACE}-{SPAN}-01"})
    (span,) = [s for s in sink.spans if s.kind == "server"]
    assert span.name == "GET /api/runner" and span.trace_id == TRACE and span.parent_id == SPAN
    assert span.attributes["http.status_code"] == 200
    answer = parse_traceparent(reply.headers["traceparent"])
    assert answer.trace_id == TRACE and answer.span_id == span.span_id
    assert span.attributes["request.id"] == reply.headers["x-request-id"]  # both ids, one request


def test_running_a_cell_through_the_api_is_one_trace_from_the_request_to_the_runner():
    app, engine = open_mode()
    with TestClient(app) as client:
        sink = Collect()
        engine.get(TelemetryProtocol).add_sink(sink)
        client.post("/api/run", json={"code": "1 + 1"})
        text = client.get("/metrics").text
    request = next(s for s in sink.spans if s.name == "POST /api/run")
    cell = next(s for s in sink.spans if s.name == "runner.run")
    assert cell.trace_id == request.trace_id and cell.parent_id == request.span_id
    assert 'nixstudio_cells_total{kind="nix",runner="simulated",outcome="ok"} 1' in text


def test_a_server_error_is_counted_as_one_and_marks_the_span():
    app, engine = open_mode()

    @app.get("/boom")
    async def boom():
        raise RuntimeError("bug")

    with TestClient(app, raise_server_exceptions=False) as client:
        sink = Collect()
        engine.get(TelemetryProtocol).add_sink(sink)
        assert client.get("/boom").status_code == 500
        text = client.get("/metrics").text
    assert 'route="/boom",status="500"} 1' in text
    assert [s.status for s in sink.spans if s.name == "GET /boom"] == ["error"]


def test_demo_accounts_show_up_in_the_account_metrics():
    app, _ = make_app()
    with TestClient(app) as client:
        client.post("/api/auth/demo")
        text = client.get("/metrics").text
    assert 'nixstudio_auth_events_total{event="demo_created"} 1' in text
    assert 'nixstudio_accounts{kind="demo"} 1' in text
