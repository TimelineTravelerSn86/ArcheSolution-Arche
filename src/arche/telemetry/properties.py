"""Settings reserved by arche.telemetry; defaults live beside the code."""

from __future__ import annotations

from arche.core import SettingRef, SettingsView
from arche.core.casts import positive_float, positive_int, to_bool, unit_float


def _text(value: object) -> str:
    return str(value).strip()


class TelemetryConfig(SettingsView):
    enabled = SettingRef(
        "telemetry_enabled",
        True,
        to_bool,
        "Turn metrics and tracing on. Off, instruments still exist but nothing is served, "
        "recorded or exported.",
    )
    service_name = SettingRef(
        "telemetry_service_name",
        "arche",
        _text,
        "What this service is called in exported traces (service.name).",
    )
    metrics_path = SettingRef(
        "telemetry_metrics_path",
        "/metrics",
        _text,
        "Where metrics are served in the Prometheus text format. Empty: not served.",
    )
    metrics_token = SettingRef(
        "telemetry_metrics_token",
        "",
        _text,
        "If set, the metrics endpoint needs `Authorization: Bearer <this>`. Metrics tell an "
        "outsider a lot about a server, so set it for anything reachable from the internet.",
    )
    max_series = SettingRef(
        "telemetry_max_series",
        2000,
        positive_int,
        "The most label sets one metric keeps. Past it new ones are dropped (and counted), so "
        "that a label made of user input cannot fill the memory.",
    )
    trace_sample = SettingRef(
        "telemetry_trace_sample",
        1.0,
        unit_float,
        "The share of new traces that are recorded, 0 to 1. A request that arrives with a "
        "traceparent follows the decision it carries.",
    )
    otlp_endpoint = SettingRef(
        "telemetry_otlp_endpoint",
        "",
        _text,
        "Where to send traces (OTLP over HTTP/JSON), e.g. http://localhost:4318. `/v1/traces` is "
        "added unless the address already ends with it. Empty: traces are not exported.",
    )
    otlp_credentials = SettingRef(
        "telemetry_otlp_credentials",
        "",
        _text,
        "Extra headers for the collector as name=value pairs separated by commas, usually "
        "authorization=Bearer ...",
    )
    otlp_interval = SettingRef(
        "telemetry_otlp_interval", 5.0, positive_float, "Seconds between sends of finished spans."
    )
    otlp_queue = SettingRef(
        "telemetry_otlp_queue",
        2048,
        positive_int,
        "Finished spans held while waiting to be sent. Past it the oldest are dropped.",
    )
