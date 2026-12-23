"""The module as a part of an engine: contract, laws, settings, health, anatomy."""

import asyncio
from pathlib import Path

from arche.audit import audit_source
from arche.core import check_laws, conformance
from arche.engine import Engine
from arche.logging import LoggerProtocol
from arche.settings import EnvSource, SettingsApi
from arche.telemetry import (
    TelemetryApi,
    TelemetryConfig,
    TelemetryProtocol,
    TelemetrySettings,
)


def settings_of(**environ):
    return SettingsApi(sources=[EnvSource(environ=environ)])


def test_the_service_honours_its_protocol_and_its_laws():
    engine = Engine(contracts="enforce").use(TelemetryApi())
    engine.wire()
    service = engine.get(TelemetryProtocol)
    assert conformance(TelemetryProtocol, service) == ()
    assert check_laws(TelemetryProtocol, service) == ()


def test_the_laws_also_hold_for_a_switched_off_service():
    from types import SimpleNamespace

    api = TelemetryApi(SimpleNamespace(telemetry_enabled=False))
    engine = Engine().use(api)
    engine.wire()
    assert check_laws(TelemetryProtocol, engine.get(TelemetryProtocol)) == ()


def test_it_reserves_its_settings_and_reads_them_from_the_engine():
    engine = Engine().use(
        settings_of(ARCHE_TELEMETRY_TRACE_SAMPLE="0.25", ARCHE_TELEMETRY_SERVICE_NAME="svc")
    )
    engine.use(TelemetryApi())
    engine.wire()
    keys = {spec.key for spec in TelemetryConfig.specs()}
    assert len(keys) == 10 and "telemetry_metrics_token" in keys
    assert isinstance(engine.get(TelemetrySettings), TelemetrySettings)
    config = engine.get(TelemetryProtocol)._config
    assert config.trace_sample == 0.25 and config.service_name == "svc"


def test_a_sensitive_setting_is_masked_where_settings_are_shown():
    from arche.settings import SettingsProtocol

    engine = Engine().use(
        settings_of(
            ARCHE_TELEMETRY_METRICS_TOKEN="hunter2",
            ARCHE_TELEMETRY_OTLP_CREDENTIALS="authorization=Bearer x",
        )
    )
    engine.use(TelemetryApi())
    engine.wire()
    settings = engine.get(SettingsProtocol)
    shown = settings.explain("telemetry_metrics_token").render()  # what a person reads
    assert "hunter2" not in shown and "***" in shown
    assert "Bearer x" not in settings.explain("telemetry_otlp_credentials").render()


def test_it_reports_health_and_degrades_when_traces_cannot_be_delivered():
    async def failing(url, body, headers):
        raise ConnectionError("no route to collector")

    async def run():
        from types import SimpleNamespace

        api = TelemetryApi(SimpleNamespace(telemetry_otlp_endpoint="http://c:4318"), post=failing)
        async with Engine().use(api) as engine:
            first = await engine.health()
            telemetry = engine.get(TelemetryProtocol)
            with telemetry.span("work"):
                pass
            await api.service._exporter.flush()
            return first, await engine.health()

    first, second = asyncio.run(run())
    assert first.ok
    health = second.components["arche.telemetry"]
    assert str(health.status) == "degraded" and "no route to collector" in health.detail


def test_degraded_too_when_metric_label_sets_are_being_dropped():
    from types import SimpleNamespace

    async def run():
        async with Engine().use(TelemetryApi(SimpleNamespace(telemetry_max_series=1))) as engine:
            counter = engine.get(TelemetryProtocol).counter("c_total", "x", ("k",))
            counter.inc(k="a")
            counter.inc(k="b")
            return await engine.health()

    report = asyncio.run(run())
    assert "dropped" in report.components["arche.telemetry"].detail


def test_it_logs_what_it_is_doing_through_the_logger_when_there_is_one():
    class Log:
        def __init__(self):
            self.records = []

        def child(self, name):
            return self

        def __getattr__(self, level):
            return lambda message, *a, **fields: self.records.append((level, message, fields))

    log = Log()
    api = TelemetryApi()
    api.connect({LoggerProtocol: log})

    async def run():
        async with Engine().use(api):
            pass

    asyncio.run(run())
    messages = [m for _, m, _ in log.records]
    assert "telemetry ready" in messages
    assert any("without a token" in m for m in messages)  # the reminder to protect /metrics


def test_the_module_follows_the_anatomy():
    import arche.telemetry as module

    assert audit_source(Path(module.__file__).parent).passes(strict=True)
