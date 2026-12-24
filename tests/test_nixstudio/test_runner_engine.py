"""The runner as an engine extension, with the real settings, logging and pool modules."""

import asyncio
import stat
import sys
import time
from types import SimpleNamespace

import pytest

from arche.core import Status
from arche.engine.presets import standard
from arche.logging import LoggerProtocol, MemorySink
from arche.pool import PoolProtocol
from arche.settings import EnvSource, SettingsApi
from nixstudio.runner import (
    CellKind,
    Execution,
    RunnerApi,
    RunnerConfig,
    RunnerProtocol,
    RunnerSettings,
    RunRequest,
)

SHIM = """#!{python}
import sys
args = sys.argv[1:]
print("shim:" + args[args.index("--expr") + 1])
"""


def run(coro):
    return asyncio.run(coro)


async def wait_async(predicate, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return
        await asyncio.sleep(0.002)
    raise AssertionError("condition not reached in time")


def build(env=None, **runner_kwargs):
    environ = {"ARCHE_LOG_CONSOLE": "false", **(env or {})}
    settings_api = SettingsApi(sources=[EnvSource(environ=environ)])
    engine = standard(settings=settings_api).use(RunnerApi(**runner_kwargs))
    return engine, settings_api


def shim(tmp_path):
    path = tmp_path / "nix-instantiate"
    path.write_text(SHIM.format(python=sys.executable))
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


class FakeReal:
    name = "subprocess"

    def available(self, kind):
        return True

    async def run(self, request, limits):
        return Execution("subprocess", "fake", stdout="real\n", exit_code=0)


# -- wiring -------------------------------------------------------------------------------
def test_the_extension_declares_what_it_provides_and_what_it_uses():
    spec = RunnerApi.spec
    assert spec.provides == (RunnerProtocol,) and spec.requires == ()
    assert {p.__name__ for p in spec.optional} == {
        "RunnerSettings",
        "LoggerProtocol",
        "PoolProtocol",
        "TelemetryProtocol",
        "WorkspaceProtocol",
    }
    assert RunnerApi.sections == ((RunnerConfig, RunnerSettings),)


def test_it_joins_the_standard_stack_after_everything_it_uses_and_reserves_its_settings():
    engine, settings_api = build()
    plan = engine.wire()
    assert plan.order == ("arche.settings", "arche.logging", "arche.pool", "nixstudio.runner")
    keys = {s.key for s in settings_api.settings.specs() if s.key.startswith("runner_")}
    assert len(keys) == 17 and "runner_mode" in keys and "runner_bash_enabled" in keys
    assert isinstance(engine.get(RunnerSettings), RunnerSettings)  # a live accessor from settings
    assert engine.get(RunnerProtocol).status().mode == "auto"


# -- configuration through settings --------------------------------------------------------
def test_the_environment_configures_the_runner_and_cells_run_through_the_pool_on_the_hosts_loop():
    engine, _ = build({"ARCHE_RUNNER_MODE": "simulated", "ARCHE_RUNNER_TIMEOUT": "3"})

    async def main():
        async with engine:
            runner, pool = engine.get(RunnerProtocol), engine.get(PoolProtocol)
            assert pool.runs_on(asyncio.get_running_loop())
            result = await runner.run(RunRequest("1 + 1"))
            await wait_async(lambda: pool.stats().succeeded == 1)
            return result, [t.name for t in pool.history()]

    result, tasks = run(main())
    assert (result.runner, result.stdout, result.ok) == ("simulated", "2\n", True)
    assert tasks == ["cell:nix"]


def test_changing_a_setting_while_running_changes_the_next_cell():
    engine, settings_api = build(
        {"ARCHE_RUNNER_MODE": "simulated"},
        adapters={
            "simulated": __import__(
                "nixstudio.runner", fromlist=["SimulatedRunner"]
            ).SimulatedRunner(),
            "subprocess": FakeReal(),
        },
    )

    async def main():
        async with engine:
            runner = engine.get(RunnerProtocol)
            before = await runner.run(RunRequest("1 + 1"))
            settings_api.settings.set("runner_mode", "subprocess")
            after = await runner.run(RunRequest("1 + 1"))
            return before.runner, after.runner

    assert run(main()) == ("simulated", "subprocess")


def test_invalid_values_are_refused_by_settings_before_the_runner_sees_them():
    engine, settings_api = build()

    async def main():
        async with engine:
            for key, bad in [
                ("runner_timeout", 0),
                ("runner_mode", "turbo"),
                ("runner_concurrency", 0),
            ]:
                with pytest.raises(ValueError, match=key):
                    settings_api.settings.set(key, bad)

    run(main())


def test_a_real_subprocess_runs_end_to_end_through_engine_settings_and_pool(tmp_path):
    engine, _ = build({"ARCHE_RUNNER_NIX_INSTANTIATE": shim(tmp_path), "ARCHE_RUNNER_NIX_ARGS": ""})

    async def main():
        async with engine:
            return await engine.get(RunnerProtocol).run(RunRequest("hello"))

    result = run(main())
    assert (result.runner, result.stdout, result.ok) == ("subprocess", "shim:hello\n", True)


def test_bash_runs_for_real_only_when_the_switch_is_on():
    async def main(env):
        engine, _ = build(env)
        async with engine:
            return await engine.get(RunnerProtocol).run(RunRequest("echo $((6*7))", CellKind.BASH))

    off = run(main({}))
    assert (
        off.runner == "simulated" and not off.ok
    )  # auto mode: bash is simulated, and it does not know this
    on = run(main({"ARCHE_RUNNER_BASH_ENABLED": "true", "ARCHE_RUNNER_SANDBOX": "none"}))
    assert (on.runner, on.stdout.strip()) == ("subprocess", "42")


# -- health -------------------------------------------------------------------------------
def health_of(env, **kwargs):
    engine, _ = build(env, **kwargs)

    async def main():
        async with engine:
            return await engine.health()

    return run(main())


def test_health_is_degraded_when_auto_mode_has_no_nix_and_down_when_subprocess_mode_needs_it():
    missing = {"ARCHE_RUNNER_NIX_INSTANTIATE": "definitely-not-installed-xyz"}
    degraded = health_of(missing)
    assert degraded.status is Status.DEGRADED
    assert "simulated" in degraded.components["nixstudio.runner"].detail
    down = health_of({**missing, "ARCHE_RUNNER_MODE": "subprocess"})
    assert down.status is Status.DOWN and "not found" in down.components["nixstudio.runner"].detail


def test_health_is_ok_for_the_simulation_and_for_a_working_real_runner(tmp_path):
    assert health_of({"ARCHE_RUNNER_MODE": "simulated"}).status is Status.OK
    ok = health_of({"ARCHE_RUNNER_NIX_INSTANTIATE": shim(tmp_path)})
    assert ok.status is Status.OK
    data = ok.components["nixstudio.runner"].data
    assert data["nix_available"] is True and data["bash_enabled"] is False


# -- logging ------------------------------------------------------------------------------
def test_the_runner_logs_under_its_own_name_and_never_the_code():
    engine, _ = build({"ARCHE_RUNNER_MODE": "simulated", "ARCHE_LOG_LEVEL": "debug"})
    engine.wire()
    memory = MemorySink()
    engine.get(LoggerProtocol).add_sink(memory)

    async def main():
        async with engine:
            await engine.get(RunnerProtocol).run(RunRequest("1 + 1"))

    run(main())
    lines = {r.message: r for r in memory.records if r.logger == "arche.runner"}
    assert lines["runner ready"].fields["mode"] == "simulated"
    assert lines["cell finished"].fields["runner"] == "simulated"
    assert "1 + 1" not in repr([r.fields for r in memory.records if r.logger == "arche.runner"])


# -- standalone ---------------------------------------------------------------------------
def test_the_extension_works_without_an_engine_and_with_explicit_settings():
    api = RunnerApi(SimpleNamespace(runner_mode="simulated"))
    result = run(api.service.run(RunRequest("1 + 1")))
    assert result.stdout == "2\n" and api.health().status is Status.OK


def test_settings_connected_later_apply_to_an_existing_service_and_explicit_ones_win():
    api = RunnerApi()
    service = api.service
    assert service.status().mode == "auto"
    api.connect({RunnerSettings: SimpleNamespace(runner_mode="simulated")})
    assert service.status().mode == "simulated"
    explicit = RunnerApi(SimpleNamespace(runner_mode="subprocess"))
    explicit.connect({RunnerSettings: SimpleNamespace(runner_mode="simulated")})
    assert explicit.service.status().mode == "subprocess"
