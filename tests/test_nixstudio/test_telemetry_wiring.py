"""What Nix Studio's own modules report to arche.telemetry: cells, fair-use decisions, accounts.

Runs the real engine (simulated runner, in-memory database) and reads the metrics as a scraper
would. The HTTP side is tested in test_app_fastapi_telemetry.py, which needs the real libraries.
"""

import asyncio
import contextlib
import re

import pytest
from auth_fakes import FakeProvider, providers_of
from fastapi_stubs import stubbed

from arche.limits import LimitsProtocol, RateLimitedError
from arche.settings import EnvSource, SettingsApi
from arche.telemetry import TelemetryProtocol
from nixstudio.auth import AuthApi, AuthProtocol
from nixstudio.runner import RunnerProtocol, RunRejectedError, RunRequest


class Collect:
    def __init__(self):
        self.spans = []

    def emit(self, span):
        self.spans.append(span)


def system(body, **env):
    """Run ``body(engine, telemetry, text)`` against Nix Studio's own engine, started."""

    def test():
        environ = {
            "ARCHE_LOG_CONSOLE": "false",
            "ARCHE_DB_PATH": ":memory:",
            "ARCHE_RUNNER_MODE": "simulated",
            **env,
        }
        with stubbed() as api:
            provider = FakeProvider()
            engine = api.app.build_engine(
                SettingsApi(sources=[EnvSource(environ=environ)]),
                auth=AuthApi(providers=providers_of(provider)),
            )

            async def main():
                async with engine:
                    telemetry = engine.get(TelemetryProtocol)
                    sink = Collect()
                    telemetry.add_sink(sink)
                    await body(engine, telemetry, sink)

            asyncio.run(main())

    test.__name__ = body.__name__
    return test


def value(text, name, **labels):
    """The number on a metrics line, or None when there is no such line."""
    wanted = ",".join(f'{k}="{v}"' for k, v in labels.items())  # in the order they were declared
    pattern = (
        rf"^{re.escape(name)}{{?{re.escape(wanted)}}}? ([0-9.e+-]+)$"
        if wanted
        else rf"^{re.escape(name)} ([0-9.e+-]+)$"
    )
    found = re.search(pattern, text, re.MULTILINE)
    return float(found.group(1)) if found else None


# -- cells ---------------------------------------------------------------------------------------
@system
async def test_every_cell_is_counted_by_kind_runner_and_outcome_and_timed(engine, telemetry, sink):
    runner = engine.get(RunnerProtocol)
    await runner.run(RunRequest("1 + 1"))
    await runner.run(RunRequest("this is not in the prepared table"))
    with pytest.raises(RunRejectedError):
        await runner.run(RunRequest("   "))
    text = await telemetry.scrape()
    assert value(text, "nixstudio_cells_total", kind="nix", runner="simulated", outcome="ok") == 1
    assert (
        value(text, "nixstudio_cells_total", kind="nix", runner="simulated", outcome="error") == 1
    )
    assert value(text, "nixstudio_cells_total", kind="nix", runner="-", outcome="rejected") == 1
    assert value(text, "nixstudio_cell_duration_seconds_count", kind="nix", runner="simulated") == 2


@system
async def test_the_runner_reports_how_busy_it_is_when_scraped(engine, telemetry, sink):
    text = await telemetry.scrape()
    assert (
        value(text, "nixstudio_runner_active") == 0 and value(text, "nixstudio_runner_waiting") == 0
    )


@system
async def test_a_cell_is_a_span_inside_the_request_that_asked_for_it(engine, telemetry, sink):
    runner = engine.get(RunnerProtocol)
    with telemetry.span("POST /run", kind="server") as request:
        await runner.run(RunRequest("1 + 1"))
    cell, outer = sink.spans
    assert cell.name == "runner.run" and cell.parent_id == request.context.span_id
    assert cell.trace_id == outer.trace_id
    assert cell.attributes["cell.kind"] == "nix" and cell.attributes["cell.runner"] == "simulated"
    assert cell.attributes["cell.exit_code"] == 0 and cell.status == "unset"


@system
async def test_a_failed_cell_marks_its_span(engine, telemetry, sink):
    await engine.get(RunnerProtocol).run(RunRequest("this is not in the prepared table"))
    (cell,) = sink.spans
    assert cell.status == "error" and cell.attributes["cell.exit_code"] != 0


# -- fair use ----------------------------------------------------------------------------------------
@system
async def test_every_fair_use_decision_is_counted_by_rule_and_outcome(engine, telemetry, sink):
    limits = engine.get(LimitsProtocol)
    for _ in range(4):
        with contextlib.suppress(RateLimitedError):  # three are allowed, then it is refused
            limits.enforce("demo", "203.0.113.5")
    text = await telemetry.scrape()
    assert value(text, "arche_limits_decisions_total", rule="demo", outcome="allowed") == 3
    assert value(text, "arche_limits_decisions_total", rule="demo", outcome="refused") == 1


# -- accounts -------------------------------------------------------------------------------------------
@system
async def test_sign_ins_demo_accounts_and_tokens_are_counted_and_accounts_are_gauged(
    engine, telemetry, sink
):
    auth = engine.get(AuthProtocol)
    demo = await auth.authenticate((await auth.demo_login()).token)
    await auth.demo_login()
    text = await telemetry.scrape()
    assert value(text, "nixstudio_auth_events_total", event="demo_created") == 2
    assert value(text, "nixstudio_accounts", kind="demo") == 2
    assert value(text, "nixstudio_accounts", kind="member") == 0
    assert value(text, "nixstudio_sessions") == 2 and value(text, "nixstudio_api_tokens") == 0
    assert demo is not None


# -- health -------------------------------------------------------------------------------------------------
@system
async def test_telemetry_is_part_of_the_engines_health(engine, telemetry, sink):
    report = await engine.health()
    assert "arche.telemetry" in report.components and report.ok


async def switched_off(engine, telemetry, sink):
    await engine.get(RunnerProtocol).run(RunRequest("1 + 1"))
    assert sink.spans == []  # no span was made
    assert (await engine.health()).ok and "nixstudio_cells_total" in await telemetry.scrape()


test_switched_off_nothing_is_recorded_but_everything_still_works = system(
    switched_off, ARCHE_TELEMETRY_ENABLED="false"
)
