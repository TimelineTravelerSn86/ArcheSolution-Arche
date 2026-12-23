"""Streaming a run: events, live output from a real process, refusals, cancellation."""

import asyncio
import os
import shutil
import time
from types import SimpleNamespace

import pytest

from arche.engine.presets import standard
from arche.pool.errors import PoolFullError
from arche.settings import EnvSource, SettingsApi
from nixstudio.runner import (
    CellKind,
    Execution,
    Limits,
    RunFinished,
    RunnerApi,
    RunnerBusyError,
    RunnerDisabledError,
    RunnerProtocol,
    RunnerService,
    RunOutput,
    RunRejectedError,
    RunRequest,
    RunStarted,
    SimulatedRunner,
    StreamingRunner,
    SubprocessRunner,
    replay,
)
from nixstudio.runner.properties import RunnerConfig

needs_bash = pytest.mark.skipif(shutil.which("bash") is None, reason="bash is not installed")


def aio(test):
    def wrapper():
        return asyncio.run(test())

    wrapper.__name__, wrapper.__doc__ = test.__name__, test.__doc__
    return wrapper


def config(**settings):
    values = {
        "runner_mode": "auto",
        "runner_bash_enabled": True,
        "runner_sandbox": "none",
        **settings,
    }
    return RunnerConfig(SimpleNamespace(**values))


def bash(code, **kw):
    return RunRequest(code, CellKind.BASH, **kw)


async def collect(events):
    return [event async for event in events]


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def dies(pid, within=3.0):
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        if not alive(pid):
            return True
        await asyncio.sleep(0.05)
    return not alive(pid)


class Scripted:
    """A streaming adapter the test drives: chunks to emit, then wait, then fail or finish."""

    name = "scripted"

    def __init__(self, chunks=(("stdout", "a"),), fail=None, hold=None):
        self.chunks, self.fail, self.hold = chunks, fail, hold
        self.cancelled = False
        self.started = asyncio.Event()

    def available(self, kind):
        return True

    async def run(self, request, limits):
        return await self.run_live(request, limits, lambda stream, text: None)

    async def run_live(self, request, limits, emit):
        try:
            for stream, text in self.chunks:
                emit(stream, text)
                await asyncio.sleep(0)
            self.started.set()
            if self.hold is not None:
                await self.hold.wait()
            if self.fail is not None:
                raise self.fail
            out = "".join(t for s, t in self.chunks if s == "stdout")
            err = "".join(t for s, t in self.chunks if s == "stderr")
            return Execution(self.name, "scripted", out, err, 0, 1.0)
        except asyncio.CancelledError:
            self.cancelled = True
            raise


class Plain:
    """An adapter that can only run to the end (no ``run_live``)."""

    name = "plain"

    def available(self, kind):
        return True

    async def run(self, request, limits):
        return Execution(self.name, "plain", "out\n", "err\n", 1, 2.0)


def service(adapter, **settings):
    cfg = config(runner_mode="simulated", **settings)
    return RunnerService(cfg, {"simulated": adapter}, backstop_grace=1.0)


# -- the events ---------------------------------------------------------------------------
def test_events_have_a_name_and_plain_data():
    execution = Execution("r", "cmd", "o", "e", 0, 1.5)
    assert (RunStarted.name, RunOutput.name, RunFinished.name) == ("started", "output", "finished")
    assert RunStarted("r").to_dict() == {"runner": "r"}
    assert RunOutput("stderr", "x").to_dict() == {"stream": "stderr", "text": "x"}
    assert RunFinished(execution).to_dict()["execution"]["ok"] is True


def test_replay_reports_a_finished_run_all_at_once():
    execution = Execution("r", "cmd", "o\n", "e\n", 1, 1.0)
    kinds = [type(event) for event in replay(execution)]
    assert kinds == [RunStarted, RunOutput, RunOutput, RunFinished]
    quiet = replay(Execution("r", "cmd", "", "", 0, 1.0))
    assert [type(event) for event in quiet] == [RunStarted, RunFinished]


def test_the_builtin_adapters_can_stream_and_a_plain_one_is_still_an_adapter():
    cfg = config()
    assert isinstance(SimulatedRunner(), StreamingRunner)
    assert isinstance(SubprocessRunner(cfg), StreamingRunner)
    assert not isinstance(Plain(), StreamingRunner)


# -- a real process, live -----------------------------------------------------------------
@needs_bash
@aio
async def test_output_arrives_while_the_process_is_still_running():
    seen = []
    started = time.perf_counter()

    def emit(stream, text):
        seen.append((time.perf_counter() - started, stream, text))

    runner = SubprocessRunner(config())
    execution = await runner.run_live(
        bash("printf one; sleep 0.5; printf two"), Limits(10, 10_000), emit
    )
    assert [(s, t) for _, s, t in seen] == [("stdout", "one"), ("stdout", "two")]
    assert seen[0][0] < 0.35 and seen[1][0] - seen[0][0] > 0.3  # "one" did not wait for the end
    assert execution.stdout == "onetwo" and execution.exit_code == 0


@needs_bash
@aio
async def test_the_two_streams_are_reported_separately():
    seen = []
    runner = SubprocessRunner(config())
    execution = await runner.run_live(
        bash("echo out; echo err >&2; exit 2"), Limits(10, 10_000), lambda s, t: seen.append((s, t))
    )
    assert sorted(seen) == [("stderr", "err\n"), ("stdout", "out\n")]
    assert (execution.stdout, execution.stderr, execution.exit_code) == ("out\n", "err\n", 2)


@needs_bash
@aio
async def test_a_character_split_across_two_reads_is_not_mangled():
    seen = []
    runner = SubprocessRunner(config())
    code = r"printf '\xc3'; sleep 0.3; printf '\xa9\n'"  # the two bytes of é, a pause between them
    execution = await runner.run_live(bash(code), Limits(10, 10_000), lambda s, t: seen.append(t))
    assert "".join(seen) == "é\n" and "\ufffd" not in "".join(seen)
    assert execution.stdout == "é\n"


@needs_bash
@aio
async def test_only_the_kept_output_is_reported_when_the_limit_is_hit():
    seen = []
    runner = SubprocessRunner(config())
    execution = await runner.run_live(
        bash("printf 0123456789ABCDEF"), Limits(10, 10), lambda s, t: seen.append(t)
    )
    assert "".join(seen) == "0123456789" and execution.truncated
    assert execution.stdout == "0123456789"


@needs_bash
@aio
async def test_a_character_cut_in_half_by_the_limit_is_reported_like_it_is_stored():
    seen = []
    runner = SubprocessRunner(config())
    execution = await runner.run_live(
        bash("printf 'é'"), Limits(10, 1), lambda s, t: seen.append(t)
    )  # only the first byte fits
    assert "".join(seen) == "\ufffd" and execution.stdout == "\ufffd" and execution.truncated


@needs_bash
@aio
async def test_run_and_run_live_agree_and_a_silent_cell_reports_nothing():
    seen = []
    runner = SubprocessRunner(config())
    request, limits = bash("true"), Limits(10, 1000)
    plain = await runner.run(request, limits)
    live = await runner.run_live(request, limits, lambda s, t: seen.append(t))
    assert seen == [] and (plain.stdout, plain.exit_code) == (live.stdout, live.exit_code) == (
        "",
        0,
    )


# -- the service's stream -----------------------------------------------------------------
@aio
async def test_a_stream_is_started_then_output_then_the_whole_execution():
    svc = service(Scripted(chunks=(("stdout", "a"), ("stderr", "b"), ("stdout", "c"))))
    events = await collect(svc.stream(RunRequest("1")))
    assert [type(e) for e in events] == [RunStarted, RunOutput, RunOutput, RunOutput, RunFinished]
    assert [(e.stream, e.text) for e in events[1:4]] == [
        ("stdout", "a"),
        ("stderr", "b"),
        ("stdout", "c"),
    ]
    assert events[0].runner == "scripted"
    finished = events[-1].execution
    assert (finished.stdout, finished.stderr, finished.exit_code) == ("ac", "b", 0)


@aio
async def test_the_simulated_runner_streams_line_by_line():
    svc = service(SimulatedRunner(line_delay=0.05))
    events = await collect(svc.stream(RunRequest("builtins.attrNames { a = 1; b = 2; }")))
    assert [type(e) for e in events] == [RunStarted, RunOutput, RunFinished]
    assert events[1].text == '[ "a" "b" ]\n'


@aio
async def test_an_adapter_that_cannot_stream_reports_everything_at_the_end():
    svc = service(Plain())
    events = await collect(svc.stream(RunRequest("1")))
    assert [(type(e).__name__, getattr(e, "stream", None)) for e in events] == [
        ("RunStarted", None),
        ("RunOutput", "stdout"),
        ("RunOutput", "stderr"),
        ("RunFinished", None),
    ]


@aio
async def test_a_stream_ends_with_what_run_would_have_returned():
    svc = service(SimulatedRunner())
    request = RunRequest("let x = 2; in x * 21")
    ran = await svc.run(request)
    streamed = (await collect(svc.stream(request)))[-1].execution
    assert (streamed.stdout, streamed.exit_code, streamed.runner) == (
        ran.stdout,
        ran.exit_code,
        ran.runner,
    )


@aio
async def test_the_slot_is_released_when_a_stream_ends_normally():
    svc = service(Scripted())
    await collect(svc.stream(RunRequest("1")))
    assert svc.status().active == 0 and svc.status().waiting == 0


# -- refusals come before the first event -------------------------------------------------
async def first_event(stream):
    return await stream.__anext__()


@aio
async def test_a_bad_cell_is_refused_before_any_event():
    svc = service(Scripted())
    for request in (RunRequest("   "), RunRequest("x" * 70_000), RunRequest("1", timeout=0)):
        with pytest.raises(RunRejectedError):
            await first_event(svc.stream(request))
    assert svc.status().active == 0


@aio
async def test_a_disabled_bash_cell_is_refused_before_any_event():
    cfg = config(runner_mode="subprocess", runner_bash_enabled=False)
    svc = RunnerService(cfg, {"simulated": SimulatedRunner(), "subprocess": SubprocessRunner(cfg)})
    with pytest.raises(RunnerDisabledError):
        await first_event(svc.stream(bash("echo hi")))


@aio
async def test_a_busy_runner_refuses_before_any_event_and_the_running_stream_is_undisturbed():
    hold = asyncio.Event()
    svc = service(Scripted(hold=hold), runner_concurrency=1, runner_queue_size=0)
    running = svc.stream(RunRequest("1"))
    assert isinstance(await first_event(running), RunStarted)
    with pytest.raises(RunnerBusyError, match="too many cells"):
        await first_event(svc.stream(RunRequest("2")))
    assert svc.status().active == 1
    hold.set()
    rest = [type(e) for e in await collect(running)]
    assert rest[-1] is RunFinished and svc.status().active == 0


@aio
async def test_a_second_stream_waits_in_the_queue_for_a_slot():
    hold = asyncio.Event()
    adapter = Scripted(hold=hold)
    svc = service(adapter, runner_concurrency=1, runner_queue_size=1)
    first = svc.stream(RunRequest("1"))
    await first_event(first)
    second = asyncio.ensure_future(collect(svc.stream(RunRequest("2"))))
    await asyncio.sleep(0.05)
    assert not second.done() and svc.status().waiting == 1
    hold.set()
    await collect(first)
    events = await asyncio.wait_for(second, 3)
    assert type(events[-1]) is RunFinished and svc.status().active == 0


class FakePool:
    """A pool whose view refuses or fails, to see how the service reacts."""

    closed = False

    def __init__(self, error):
        self.error = error

    def with_options(self, **options):
        return self

    async def run(self, fn, *args, **kwargs):
        raise self.error


@aio
async def test_a_full_pool_refuses_before_any_event_and_frees_the_slot():
    svc = service(Scripted())
    svc.use_pool(FakePool(PoolFullError("thread", 4)))
    with pytest.raises(RunnerBusyError, match="pool is full"):
        await first_event(svc.stream(RunRequest("1")))
    assert svc.status().active == 0


# -- failure and early exit ---------------------------------------------------------------
@aio
async def test_an_adapter_that_fails_mid_run_raises_after_its_output_and_frees_the_slot():
    svc = service(Scripted(chunks=(("stdout", "partial"),), fail=RuntimeError("boom")))
    seen = []
    with pytest.raises(RuntimeError, match="boom"):
        async for event in svc.stream(RunRequest("1")):
            seen.append(type(event))
    assert seen == [RunStarted, RunOutput] and svc.status().active == 0


@aio
async def test_closing_a_stream_early_cancels_the_run_and_frees_the_slot():
    hold = asyncio.Event()
    adapter = Scripted(hold=hold)
    svc = service(adapter)
    stream = svc.stream(RunRequest("1"))
    await first_event(stream)
    await adapter.started.wait()
    await stream.aclose()
    assert adapter.cancelled and svc.status().active == 0


@aio
async def test_cancelling_whoever_reads_the_stream_cancels_the_run():
    hold = asyncio.Event()
    adapter = Scripted(hold=hold)
    svc = service(adapter)

    async def read_everything():
        async for _ in svc.stream(RunRequest("1")):
            pass

    reader = asyncio.ensure_future(read_everything())
    await adapter.started.wait()
    reader.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reader
    assert adapter.cancelled and svc.status().active == 0


@aio
async def test_a_timed_out_run_streams_what_it_printed_and_says_it_timed_out():
    svc = service(SimulatedRunner(delay=5))  # cannot answer within the budget
    events = await collect(svc.stream(RunRequest("1 + 1", timeout=0.2)))
    assert events[-1].execution.timed_out and svc.status().active == 0


# -- killing a real process ---------------------------------------------------------------
async def pid_of(stream):
    async for event in stream:
        if isinstance(event, RunOutput):
            return int(event.text)
    raise AssertionError("no output")


@needs_bash
@aio
async def test_closing_the_stream_kills_the_real_process():
    cfg = config()
    svc = RunnerService(cfg, {"simulated": SimulatedRunner(), "subprocess": SubprocessRunner(cfg)})
    stream = svc.stream(bash("echo $$; sleep 30"))
    pid = await pid_of(stream)
    assert alive(pid)
    await stream.aclose()
    assert await dies(pid) and svc.status().active == 0


@needs_bash
@aio
async def test_cancelling_the_reader_kills_the_real_process_even_through_the_pool():
    environ = {
        "ARCHE_LOG_CONSOLE": "false",
        "ARCHE_RUNNER_MODE": "subprocess",
        "ARCHE_RUNNER_BASH_ENABLED": "true",
        "ARCHE_RUNNER_SANDBOX": "none",
    }
    engine = standard(settings=SettingsApi(sources=[EnvSource(environ=environ)])).use(RunnerApi())
    async with engine:
        svc = engine.get(RunnerProtocol)
        found = asyncio.get_running_loop().create_future()

        async def read():
            async for event in svc.stream(bash("echo $$; sleep 30")):
                if isinstance(event, RunOutput) and not found.done():
                    found.set_result(int(event.text))

        reader = asyncio.ensure_future(read())
        pid = await asyncio.wait_for(found, 5)
        assert alive(pid)
        reader.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reader
        assert await dies(pid) and svc.status().active == 0


@needs_bash
@aio
async def test_a_process_that_outlives_its_timeout_is_killed_while_streaming():
    cfg = config()
    svc = RunnerService(cfg, {"simulated": SimulatedRunner(), "subprocess": SubprocessRunner(cfg)})
    seen = []
    async for event in svc.stream(bash("echo $$; echo started; sleep 30", timeout=0.4)):
        seen.append(event)
    pid = int(seen[1].text.split()[0])  # the two echos may arrive as one chunk
    finished = seen[-1].execution
    assert finished.timed_out and "started" in finished.stdout and await dies(pid)


@needs_bash
@aio
async def test_streams_through_the_pool_report_live_too():
    environ = {
        "ARCHE_LOG_CONSOLE": "false",
        "ARCHE_RUNNER_MODE": "subprocess",
        "ARCHE_RUNNER_BASH_ENABLED": "true",
        "ARCHE_RUNNER_SANDBOX": "none",
    }
    engine = standard(settings=SettingsApi(sources=[EnvSource(environ=environ)])).use(RunnerApi())
    async with engine:
        svc = engine.get(RunnerProtocol)
        started = time.perf_counter()
        arrivals = []
        async for event in svc.stream(bash("echo first; sleep 0.5; echo second")):
            if isinstance(event, RunOutput):
                arrivals.append((time.perf_counter() - started, event.text))
        assert [t for _, t in arrivals] == ["first\n", "second\n"]
        assert arrivals[0][0] < 0.4 < arrivals[1][0]


@needs_bash
@aio
async def test_output_is_live_when_the_pool_runs_adapters_on_its_own_loop_thread():
    """With ``pool_loop = own`` the adapter's ``emit`` is called from another thread, so the
    hand-off to the reader's loop must be thread-safe or the reader sleeps through it."""
    environ = {
        "ARCHE_LOG_CONSOLE": "false",
        "ARCHE_RUNNER_MODE": "subprocess",
        "ARCHE_RUNNER_BASH_ENABLED": "true",
        "ARCHE_RUNNER_SANDBOX": "none",
        "ARCHE_POOL_LOOP": "own",
    }
    engine = standard(settings=SettingsApi(sources=[EnvSource(environ=environ)])).use(RunnerApi())
    async with engine:
        svc = engine.get(RunnerProtocol)
        started = time.perf_counter()
        arrivals = []
        async for event in svc.stream(bash("echo first; sleep 1; echo second")):
            if isinstance(event, RunOutput):
                arrivals.append((time.perf_counter() - started, event.text))
        assert [t for _, t in arrivals] == ["first\n", "second\n"]
        assert arrivals[0][0] < 0.6  # delivered while the process still had a second to run


@aio
async def test_a_streamed_run_is_logged_like_a_plain_one():
    lines = []

    class Logger:
        def __getattr__(self, level):
            return lambda message, **fields: lines.append((level, message, fields))

    cfg = config(runner_mode="simulated")
    svc = RunnerService(cfg, {"simulated": SimulatedRunner()}, logger=Logger())
    await collect(svc.stream(RunRequest("1 + 1")))
    finished = [f for _, message, f in lines if message == "cell finished"]
    assert len(finished) == 1 and finished[0]["exit_code"] == 0 and finished[0]["kind"] == "nix"
    slow = RunnerService(
        cfg, {"simulated": SimulatedRunner(delay=5)}, logger=Logger(), backstop_grace=1
    )
    await collect(slow.stream(RunRequest("1 + 1", timeout=0.2)))
    assert [m for _, m, _ in lines].count("cell timed out") == 1
