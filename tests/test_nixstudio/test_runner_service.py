import asyncio
import time
from types import SimpleNamespace

import pytest

from arche.pool import Pool, PoolClosedError, PoolFullError, TaskTimeoutError
from nixstudio.runner import (
    CellKind,
    EvalMode,
    Execution,
    RunnerBusyError,
    RunnerConfig,
    RunnerDisabledError,
    RunnerService,
    RunnerUnavailableError,
    RunRejectedError,
    RunRequest,
)


async def wait_async(predicate, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return
        await asyncio.sleep(0.002)
    raise AssertionError("condition not reached in time")


class FakeRunner:
    """Records what it was asked; can be held open with a gate."""

    def __init__(
        self, name, *, kinds=(CellKind.NIX, CellKind.BASH), gate=None, ignore_limits=False
    ):
        self.name, self.kinds, self.gate, self.ignore_limits = name, set(kinds), gate, ignore_limits
        self.calls = []

    def available(self, kind):
        return kind in self.kinds

    async def run(self, request, limits):
        self.calls.append((request, limits))
        if self.ignore_limits:
            await asyncio.sleep(30)
        if self.gate is not None:
            await self.gate.wait()
        return Execution(self.name, "cmd", stdout=f"{self.name}:{request.code}", exit_code=0)


class FakeLog:
    def __init__(self):
        self.records = []

    def _add(self, level, message, fields):
        self.records.append((level, message, fields))

    def debug(self, message, *a, exc_info=None, **f):
        self._add("debug", message, f)

    def info(self, message, *a, exc_info=None, **f):
        self._add("info", message, f)

    def warning(self, message, *a, exc_info=None, **f):
        self._add("warning", message, f)

    def error(self, message, *a, exc_info=None, **f):
        self._add("error", message, f)

    def messages(self, level=None):
        return [m for lv, m, _ in self.records if level is None or lv == level]


def build(settings=None, *, simulated=None, real=None, **kwargs):
    settings = settings if settings is not None else SimpleNamespace()
    adapters = {"simulated": simulated or FakeRunner("simulated")}
    if real is not None:
        adapters["subprocess"] = real
    return RunnerService(RunnerConfig(settings), adapters, **kwargs), adapters


def run(coro):
    return asyncio.run(coro)


# -- validation ---------------------------------------------------------------------------
@pytest.mark.parametrize("code", ["", "   ", "\n\t "])
def test_an_empty_cell_is_rejected(code):
    service, _ = build()
    with pytest.raises(RunRejectedError, match="empty"):
        run(service.run(RunRequest(code)))


def test_the_size_limit_counts_utf8_bytes_not_characters():
    service, adapters = build(SimpleNamespace(runner_max_code_bytes=10))
    run(service.run(RunRequest("x" * 10)))  # exactly at the limit
    with pytest.raises(RunRejectedError, match=r"11 bytes; the limit is 10"):
        run(service.run(RunRequest("x" * 11)))
    with pytest.raises(RunRejectedError, match="bytes"):
        run(service.run(RunRequest("é" * 6)))  # 6 characters, 12 bytes
    assert len(adapters["simulated"].calls) == 1


@pytest.mark.parametrize("timeout", [0, -1])
def test_a_non_positive_timeout_is_rejected(timeout):
    service, _ = build()
    with pytest.raises(RunRejectedError, match="timeout"):
        run(service.run(RunRequest("1", timeout=timeout)))


# -- limits -------------------------------------------------------------------------------
def test_limits_come_from_settings_can_be_lowered_per_request_and_are_capped():
    service, adapters = build(
        SimpleNamespace(runner_timeout=4, runner_max_timeout=9, runner_max_output_bytes=123)
    )
    for timeout in (None, 1.5, 100):
        run(service.run(RunRequest("1", timeout=timeout)))
    assert [limits.timeout for _r, limits in adapters["simulated"].calls] == [4.0, 1.5, 9.0]
    assert {limits.max_output_bytes for _r, limits in adapters["simulated"].calls} == {123}


def test_the_caps_default_to_on_and_are_resolved_into_bytes_and_cpu_seconds():
    service, adapters = build(SimpleNamespace(runner_timeout=10, runner_max_timeout=60))
    run(service.run(RunRequest("1")))
    ((_r, limits),) = adapters["simulated"].calls
    assert limits.max_memory_bytes == 2048 * 1024 * 1024
    assert limits.max_file_bytes == 64 * 1024 * 1024
    assert limits.max_cpu_seconds == 40  # the 10 s timeout x the default factor of 4


def test_the_cpu_cap_follows_the_timeout_the_cell_was_actually_given():
    service, adapters = build(
        SimpleNamespace(runner_timeout=10, runner_max_timeout=20, runner_cpu_factor=2.5)
    )
    for timeout in (None, 0.2, 100):
        run(service.run(RunRequest("1", timeout=timeout)))
    # 25; never below one second even for a tiny timeout; and capped with the timeout (20 x 2.5)
    assert [lim.max_cpu_seconds for _r, lim in adapters["simulated"].calls] == [25, 1, 50]


def test_each_cap_can_be_switched_off_with_zero():
    service, adapters = build(
        SimpleNamespace(runner_memory_limit_mb=0, runner_cpu_factor=0, runner_file_limit_mb=0)
    )
    run(service.run(RunRequest("1")))
    ((_r, limits),) = adapters["simulated"].calls
    assert (limits.max_memory_bytes, limits.max_cpu_seconds, limits.max_file_bytes) == (0, 0, 0)


# -- choosing an adapter ------------------------------------------------------------------
def chosen(service, request):
    return run(service.run(request)).runner


def test_simulated_mode_never_touches_the_real_adapter():
    real = FakeRunner("subprocess")
    service, _ = build(SimpleNamespace(runner_mode="simulated"), real=real)
    assert chosen(service, RunRequest("1")) == "simulated" and real.calls == []


def test_subprocess_mode_requires_the_real_adapter_and_says_so_when_it_is_missing():
    service, _ = build(SimpleNamespace(runner_mode="subprocess"), real=FakeRunner("subprocess"))
    assert chosen(service, RunRequest("1")) == "subprocess"
    missing, _ = build(
        SimpleNamespace(runner_mode="subprocess"), real=FakeRunner("subprocess", kinds=())
    )
    with pytest.raises(RunnerUnavailableError, match="not installed"):
        run(missing.run(RunRequest("1")))
    none_at_all, _ = build(SimpleNamespace(runner_mode="subprocess"))
    with pytest.raises(RunnerUnavailableError):
        run(none_at_all.run(RunRequest("1")))


def test_auto_mode_uses_real_nix_when_present_and_the_simulation_otherwise():
    present, _ = build(real=FakeRunner("subprocess"))
    assert chosen(present, RunRequest("1")) == "subprocess"
    absent, _ = build(real=FakeRunner("subprocess", kinds=()))
    assert chosen(absent, RunRequest("1")) == "simulated"
    no_real, _ = build()
    assert chosen(no_real, RunRequest("1")) == "simulated"


def test_bash_is_simulated_in_auto_mode_and_refused_in_subprocess_mode_unless_enabled():
    real = FakeRunner("subprocess")
    auto, _ = build(real=real)
    assert chosen(auto, RunRequest("echo", CellKind.BASH)) == "simulated"
    assert chosen(auto, RunRequest("1")) == "subprocess"  # nix cells are unaffected
    strict, _ = build(SimpleNamespace(runner_mode="subprocess"), real=real)
    with pytest.raises(RunnerDisabledError, match="runner_bash_enabled"):
        run(strict.run(RunRequest("echo", CellKind.BASH)))
    assert real.calls == [] or all(r.kind is CellKind.NIX for r, _l in real.calls)


def test_enabling_bash_lets_it_run_for_real_in_both_modes():
    real = FakeRunner("subprocess")
    for mode in ("auto", "subprocess"):
        service, _ = build(SimpleNamespace(runner_mode=mode, runner_bash_enabled=True), real=real)
        assert chosen(service, RunRequest("echo", CellKind.BASH)) == "subprocess"


def test_bash_missing_from_the_machine_falls_back_in_auto_mode():
    real = FakeRunner("subprocess", kinds=(CellKind.NIX,))
    service, _ = build(SimpleNamespace(runner_bash_enabled=True), real=real)
    assert chosen(service, RunRequest("echo", CellKind.BASH)) == "simulated"


def test_mode_and_bash_switches_apply_to_the_very_next_cell():
    settings = SimpleNamespace(runner_mode="simulated")
    service, _ = build(settings, real=FakeRunner("subprocess"))
    assert chosen(service, RunRequest("1")) == "simulated"
    settings.runner_mode = "auto"
    assert chosen(service, RunRequest("1")) == "subprocess"
    settings.runner_mode = "subprocess"
    with pytest.raises(RunnerDisabledError):
        run(service.run(RunRequest("echo", CellKind.BASH)))
    settings.runner_bash_enabled = True
    assert chosen(service, RunRequest("echo", CellKind.BASH)) == "subprocess"


# -- admission control --------------------------------------------------------------------
def test_at_most_n_cells_run_at_once_a_short_queue_waits_and_the_rest_are_turned_away():
    async def scenario():
        gate = asyncio.Event()
        sim = FakeRunner("simulated", gate=gate)
        service, _ = build(
            SimpleNamespace(runner_concurrency=2, runner_queue_size=1), simulated=sim
        )
        running = [asyncio.ensure_future(service.run(RunRequest(f"c{n}"))) for n in range(3)]
        await wait_async(lambda: service.status().active == 2 and service.status().waiting == 1)
        assert len(sim.calls) == 2  # the third is waiting, not running
        with pytest.raises(RunnerBusyError, match="try again"):
            await service.run(RunRequest("c3"))
        gate.set()
        results = await asyncio.gather(*running)
        assert sorted(r.stdout for r in results) == ["simulated:c0", "simulated:c1", "simulated:c2"]
        assert (service.status().active, service.status().waiting) == (0, 0)

    run(scenario())


def test_a_queue_size_of_zero_means_no_waiting_at_all():
    async def scenario():
        gate = asyncio.Event()
        service, _ = build(
            SimpleNamespace(runner_concurrency=1, runner_queue_size=0),
            simulated=FakeRunner("simulated", gate=gate),
        )
        first = asyncio.ensure_future(service.run(RunRequest("a")))
        await wait_async(lambda: service.status().active == 1)
        with pytest.raises(RunnerBusyError):
            await service.run(RunRequest("b"))
        gate.set()
        await first

    run(scenario())


def test_a_waiting_caller_that_gives_up_frees_its_place_in_the_queue():
    async def scenario():
        gate = asyncio.Event()
        service, _ = build(
            SimpleNamespace(runner_concurrency=1, runner_queue_size=1),
            simulated=FakeRunner("simulated", gate=gate),
        )
        first = asyncio.ensure_future(service.run(RunRequest("a")))
        waiter = asyncio.ensure_future(service.run(RunRequest("b")))
        await wait_async(lambda: service.status().waiting == 1)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        assert service.status().waiting == 0
        late = asyncio.ensure_future(service.run(RunRequest("c")))  # the freed place is usable
        await wait_async(lambda: service.status().waiting == 1)
        gate.set()
        await asyncio.gather(first, late)

    run(scenario())


def test_a_crashing_adapter_still_releases_its_slot():
    class Crashing(FakeRunner):
        async def run(self, request, limits):
            raise RuntimeError("adapter bug")

    async def scenario():
        service, _ = build(
            SimpleNamespace(runner_concurrency=1, runner_queue_size=0),
            simulated=Crashing("simulated"),
        )
        for _ in range(3):
            with pytest.raises(RuntimeError, match="adapter bug"):
                await service.run(
                    RunRequest("x")
                )  # a leaked slot would turn this into RunnerBusyError
        assert service.status().active == 0

    run(scenario())


# -- the pool -----------------------------------------------------------------------------
def test_with_a_pool_each_cell_is_a_counted_named_task_on_the_hosts_loop():
    async def scenario():
        pool = Pool()
        pool.bind_loop(asyncio.get_running_loop())
        service, adapters = build(pool=pool)
        try:
            result = await service.run(RunRequest("1"))
            await wait_async(lambda: pool.stats().succeeded == 1)
            assert result.stdout == "simulated:1"
            assert [t.name for t in pool.history()] == ["cell:nix"]
            await service.run(RunRequest("echo", CellKind.BASH))
            await wait_async(lambda: pool.stats().succeeded == 2)
            assert [t.name for t in pool.history()] == ["cell:bash", "cell:nix"]
        finally:
            await pool.ashutdown()

    run(scenario())


def test_a_hung_adapter_is_stopped_by_the_pool_backstop_and_reported_as_timed_out():
    async def scenario():
        pool = Pool()
        pool.bind_loop(asyncio.get_running_loop())
        service, _ = build(
            SimpleNamespace(runner_timeout=0.05),
            simulated=FakeRunner("simulated", ignore_limits=True),
            pool=pool,
            backstop_grace=0.05,
        )
        try:
            result = await service.run(RunRequest("1"))
            await wait_async(lambda: pool.stats().timed_out == 1)
            return result
        finally:
            await pool.ashutdown()

    result = run(scenario())
    assert result.timed_out and not result.ok and "stopped responding" in result.stderr


def test_the_pool_backstop_is_longer_than_the_adapters_own_timeout_so_it_never_pre_empts_it():
    """The adapter reports its own timeout properly (with partial output). If the pool's limit
    were equal, the two would race and the structured result could be lost."""
    seen = {}

    class RecordingPool:
        def with_options(self, **options):
            seen.update(options)
            return self

        async def run(self, fn, *args):
            return await fn(*args)

    service, _ = build(SimpleNamespace(runner_timeout=7), pool=RecordingPool(), backstop_grace=2.5)
    run(service.run(RunRequest("1")))
    assert seen == {"name": "cell:nix", "timeout": 9.5, "retries": 0}  # 7 + 2.5, never retried


def test_pool_refusals_become_runner_errors():
    class RefusingPool:
        def __init__(self, error):
            self.error = error

        def with_options(self, **options):
            return self

        async def run(self, fn, *args):
            raise self.error

    service, _ = build(pool=RefusingPool(PoolFullError("async", 5)))
    with pytest.raises(RunnerBusyError, match="pool is full"):
        run(service.run(RunRequest("1")))
    service, _ = build(pool=RefusingPool(PoolClosedError("closed")))
    with pytest.raises(RunnerUnavailableError, match="shutting down"):
        run(service.run(RunRequest("1")))
    service, _ = build(pool=RefusingPool(TaskTimeoutError("t", 1.0)))
    assert run(service.run(RunRequest("1"))).timed_out


def test_the_pool_can_be_connected_after_the_service_exists():
    async def scenario():
        service, _ = build()
        await service.run(RunRequest("1"))  # no pool yet: runs directly
        pool = Pool()
        pool.bind_loop(asyncio.get_running_loop())
        service.use_pool(pool)
        try:
            await service.run(RunRequest("2"))
            await wait_async(lambda: pool.stats().succeeded == 1)
        finally:
            await pool.ashutdown()

    run(scenario())


# -- logging ------------------------------------------------------------------------------
def test_results_are_logged_without_the_users_code():
    log = FakeLog()
    service, _ = build(logger=log)
    run(service.run(RunRequest("super-secret-expression")))
    assert log.messages("debug") == ["cell finished"]
    assert "super-secret-expression" not in repr(log.records)
    fields = log.records[0][2]
    assert (fields["runner"], fields["kind"], fields["mode"], fields["code_bytes"]) == (
        "simulated",
        "nix",
        "eval",
        len("super-secret-expression"),
    )


def test_timeouts_and_busy_rejections_are_warnings():
    log = FakeLog()

    class TimesOut(FakeRunner):
        async def run(self, request, limits):
            return Execution(self.name, "c", timed_out=True)

    service, _ = build(simulated=TimesOut("simulated"), logger=log)
    run(service.run(RunRequest("1")))
    assert log.messages("warning") == ["cell timed out"]

    async def busy():
        gate = asyncio.Event()
        svc, _ = build(
            SimpleNamespace(runner_concurrency=1, runner_queue_size=0),
            simulated=FakeRunner("simulated", gate=gate),
            logger=log,
        )
        first = asyncio.ensure_future(svc.run(RunRequest("a")))
        await wait_async(lambda: svc.status().active == 1)
        with pytest.raises(RunnerBusyError):
            await svc.run(RunRequest("b"))
        gate.set()
        await first

    run(busy())
    assert "runner busy" in log.messages("warning")


def test_status_reports_configuration_and_whether_nix_is_there():
    service, _ = build(
        SimpleNamespace(runner_concurrency=3, runner_queue_size=5, runner_bash_enabled=True),
        real=FakeRunner("subprocess"),
    )
    status = service.status()
    assert (status.mode, status.nix_available, status.bash_enabled) == ("auto", True, True)
    assert (status.concurrency, status.queue_size, status.active) == (3, 5, 0)
    assert build()[0].status().nix_available is False


def test_instantiate_mode_and_json_flag_reach_the_adapter_untouched():
    service, adapters = build()
    run(service.run(RunRequest("1", mode=EvalMode.INSTANTIATE, json_output=True)))
    request, _limits = adapters["simulated"].calls[0]
    assert request.mode is EvalMode.INSTANTIATE and request.json_output is True
