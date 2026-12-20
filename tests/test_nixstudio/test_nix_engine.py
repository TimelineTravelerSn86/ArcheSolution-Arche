"""The nix extension in an engine, and the helper that moves work off the event loop."""

import asyncio
import os
import shutil
import stat
import threading

import pytest

from arche.engine.presets import standard
from arche.pool.errors import PoolClosedError, PoolFullError
from arche.settings import EnvSource, SettingsApi
from nixstudio.nix import NixApi, NixConfig, NixProtocol, NixSettings, offload

needs_bash = pytest.mark.skipif(shutil.which("bash") is None, reason="bash is not installed")


def run(coro):
    return asyncio.run(coro)


def fake_nix(tmp_path, version="2.24.9"):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    script = bin_dir / "nix"
    script.write_text(f'#!/usr/bin/env bash\necho "nix (Nix) {version}"\n')
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return str(bin_dir)


def build(env=None):
    environ = {"ARCHE_LOG_CONSOLE": "false", **(env or {})}
    return standard(settings=SettingsApi(sources=[EnvSource(environ=environ)])).use(NixApi())


def test_the_extension_declares_what_it_provides_and_reserves_six_settings():
    assert NixApi.spec.provides == (NixProtocol,) and NixApi.spec.requires == ()
    assert NixApi.sections == ((NixConfig, NixSettings),)
    assert {s.key for s in NixConfig.specs()} == {
        "nix_command",
        "nix_args",
        "nix_timeout",
        "nix_max_output_bytes",
        "nix_resolve_symlinks",
        "nix_allow_installables",
    }
    assert all(s.doc for s in NixConfig.specs())


def test_defaults_are_cautious():
    config = NixConfig(None)
    assert (config.command, config.resolve_symlinks, config.allow_installables) == (
        "nix",
        True,
        False,
    )
    assert "nix-command" in config.args


@needs_bash
def test_starting_reads_the_version_and_health_reports_it(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", fake_nix(tmp_path) + os.pathsep + os.environ["PATH"])
    engine = build()

    async def main():
        async with engine:
            nix = engine.get(NixProtocol)
            return nix.available, nix.version, (await engine.health()).components["nixstudio.nix"]

    available, version, health = run(main())
    assert available and version == "2.24.9"
    assert health.status.value == "ok" and health.data["version"] == "2.24.9"


def test_the_app_starts_without_nix_and_says_so(monkeypatch):
    engine = build({"ARCHE_NIX_COMMAND": "no-such-nix-anywhere"})

    async def main():
        async with engine:
            nix = engine.get(NixProtocol)
            return nix.available, nix.version, (await engine.health()).components["nixstudio.nix"]

    available, version, health = run(main())
    assert not available and version is None
    assert health.status.value == "ok" and health.data["available"] is False


def test_the_environment_and_runtime_changes_configure_it():
    engine = build({"ARCHE_NIX_ALLOW_INSTALLABLES": "true", "ARCHE_NIX_TIMEOUT": "7"})

    async def main():
        async with engine:
            nix = engine.get(NixProtocol)
            assert nix.allows_installables
            settings = engine.get(NixSettings)
            assert settings.nix_timeout == 7.0
            return nix.resolve_target("nixpkgs#hello")

    assert run(main()) == "nixpkgs#hello"


# -- offload ------------------------------------------------------------------------------
class View:
    def __init__(self, pool):
        self.pool = pool

    async def run(self, fn, *args, **kwargs):
        self.pool.calls.append(fn)
        if self.pool.error:
            raise self.pool.error
        return fn(*args, **kwargs)


class Pool:
    def __init__(self, error=None, closed=False):
        self.error, self.closed, self.calls, self.options = error, closed, [], None

    def with_options(self, **options):
        self.options = options
        return View(self)


def busy():
    return RuntimeError("busy")


def test_work_runs_on_another_thread_when_there_is_no_pool():
    main = threading.get_ident()
    assert run(offload(None, "x", threading.get_ident, on_busy=busy)) != main
    assert run(offload(None, "x", lambda a, b=0: a + b, 1, b=2, on_busy=busy)) == 3


def test_work_goes_through_the_pool_when_there_is_one():
    pool = Pool()
    assert run(offload(pool, "closure", lambda a: a * 2, 21, on_busy=busy)) == 42
    assert len(pool.calls) == 1 and pool.options == {"name": "closure", "timeout": 0, "retries": 0}


def test_a_full_pool_becomes_the_callers_own_busy_error():
    with pytest.raises(RuntimeError, match="busy"):
        run(offload(Pool(error=PoolFullError("thread", 4)), "x", lambda: 1, on_busy=busy))


def test_a_closing_pool_does_not_stop_the_work():
    assert run(offload(Pool(error=PoolClosedError("closed")), "x", lambda: 5, on_busy=busy)) == 5
    assert run(offload(Pool(closed=True), "x", lambda: 6, on_busy=busy)) == 6


def test_errors_from_the_work_itself_pass_through_untouched():
    with pytest.raises(ZeroDivisionError):
        run(offload(None, "x", lambda: 1 / 0, on_busy=busy))
    with pytest.raises(ZeroDivisionError):
        run(offload(Pool(), "x", lambda: 1 / 0, on_busy=busy))


def test_the_work_really_leaves_the_event_loop_so_the_loop_stays_responsive():
    async def main():
        ticks = []

        async def ticker():
            for _ in range(5):
                ticks.append(1)
                await asyncio.sleep(0.02)

        slow = offload(None, "x", lambda: __import__("time").sleep(0.2), on_busy=busy)
        await asyncio.gather(slow, ticker())
        return len(ticks)

    assert run(main()) == 5
