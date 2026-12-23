"""The exporter over a real HTTP connection, to a collector that is a few lines of standard
library. Skipped without httpx (``uv sync`` installs it)."""

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

pytest.importorskip("httpx")

from arche.engine import Engine
from arche.telemetry import TelemetryApi, TelemetryProtocol


class Collector:
    def __init__(self, status=200):
        self.requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                outer.requests.append((self.path, dict(self.headers), json.loads(body)))
                self.send_response(status)
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def spans_of(body):
    return body["resourceSpans"][0]["scopeSpans"][0]["spans"]


def test_finished_spans_reach_a_collector_as_otlp_json_with_the_configured_headers():
    from types import SimpleNamespace

    collector = Collector()
    try:

        async def run():
            settings = SimpleNamespace(
                telemetry_otlp_endpoint=collector.url,
                telemetry_otlp_credentials="authorization=Bearer abc, x-team=blue",
                telemetry_service_name="svc",
                telemetry_otlp_interval=0.05,
            )
            async with Engine().use(TelemetryApi(settings)) as engine:
                telemetry = engine.get(TelemetryProtocol)
                with telemetry.span("outer", kind="server"), telemetry.span("inner", rows=3):
                    pass
                await asyncio.sleep(0.4)  # one export interval is 50 ms
                return telemetry.status()

        status = asyncio.run(run())
    finally:
        collector.close()

    ((path, headers, body),) = collector.requests
    assert path == "/v1/traces"
    assert headers["authorization"] == "Bearer abc" and headers["x-team"] == "blue"
    assert headers["Content-Type"].startswith("application/json")
    resource = body["resourceSpans"][0]["resource"]["attributes"]
    assert {"key": "service.name", "value": {"stringValue": "svc"}} in resource
    inner, outer = spans_of(body)
    assert inner["parentSpanId"] == outer["spanId"] and inner["traceId"] == outer["traceId"]
    assert outer["kind"] == 2 and "parentSpanId" not in outer
    assert status.exported == 2 and status.export_failures == 0 and status.exporter == "otlp"


def test_a_collector_that_answers_with_an_error_is_reported_not_raised():
    from types import SimpleNamespace

    collector = Collector(status=503)
    try:

        async def run():
            settings = SimpleNamespace(
                telemetry_otlp_endpoint=collector.url, telemetry_otlp_interval=0.05
            )
            async with Engine().use(TelemetryApi(settings)) as engine:
                telemetry = engine.get(TelemetryProtocol)
                with telemetry.span("work"):
                    pass
                await asyncio.sleep(0.4)
                return telemetry.status(), await engine.health()

        status, health = asyncio.run(run())
    finally:
        collector.close()
    assert status.export_failures >= 1 and "503" in status.last_error
    assert str(health.components["arche.telemetry"].status) == "degraded"
