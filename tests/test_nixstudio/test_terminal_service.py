"""The terminal service: who may open a session, how long it lives, what a line may be, how much
output is kept, and that a session runs one command at a time. Plus the engine connector."""

import asyncio
from types import SimpleNamespace

import pytest
from terminal_helpers import OWNER, simulated_runner

from arche.core import Status
from arche.engine.presets import standard
from arche.settings import EnvSource, SettingsApi
from nixstudio.catalog import curated_scripts
from nixstudio.runner import Execution, RunnerApi, RunnerProtocol
from nixstudio.terminal import (
    InvalidCommandLineError,
    InvalidSessionRequestError,
    SessionBusyError,
    SessionLimitError,
    SessionNotFoundError,
    TerminalApi,
    TerminalConfig,
    TerminalProtocol,
    TerminalService,
    TerminalSettings,
    Turn,
    Universe,
    builtin_registry,
    clip,
    valid_name,
)


class Clock:
    """Time that only moves when the test says so."""

    def __init__(self, start=1000.0):
        self.now = start

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class Recorder:
    """A logger that keeps what it is told, to see what the service reports."""

    def __init__(self):
        self.records = []

    def __getattr__(self, level):
        return lambda message, *args, exc_info=None, **fields: self.records.append(
            (level, message, fields)
        )


def make(runner=None, clock=None, logger=None, **settings):
    config = TerminalConfig(SimpleNamespace(**settings) if settings else None)
    ids = iter(f"s{n}" for n in range(1, 1000))
    return TerminalService(
        config,
        runner=runner,
        clock=clock or Clock(),
        logger=logger,
        session_id=lambda: next(ids),
    )


def run(coro):
    return asyncio.run(coro)


class GatedRunner:
    """A runner whose evaluation waits for the test to let it finish."""

    def __init__(self):
        self.started = asyncio.Event()
        self.gate = asyncio.Event()

    async def run(self, request):
        self.started.set()
        await self.gate.wait()
        return Execution("gated", "cmd", "done\n", "", 0, 1.0)


# -- opening, finding, closing -------------------------------------------------------------
def test_a_new_session_is_a_fresh_machine_with_a_prompt_and_nothing_typed_yet():
    service = make()
    info = service.open(OWNER)
    assert info.id == "s1"
    assert (info.user, info.hostname, info.cwd) == ("demo", "nixos", "/home/demo")
    assert (info.prompt, info.mode) == ("[demo@nixos:~]$ ", "shell")
    assert (info.shell_depth, info.commands) == (0, 0)
    assert info.created_at == info.last_used_at == 1000.0
    assert service.open(OWNER).id == "s2"  # each one is its own


def test_a_session_can_be_given_a_host_name_and_a_bad_one_is_refused():
    service = make()
    assert service.open(OWNER, hostname="lab-1").hostname == "lab-1"
    for bad in ("", "has space", "x" * 33, "bad/name", "semi;colon"):
        with pytest.raises(InvalidSessionRequestError, match="host name must be 1 to 32"):
            service.open(OWNER, hostname=bad)
    with pytest.raises(InvalidSessionRequestError, match="must be text"):
        service.open(OWNER, hostname=5)  # not quietly turned into "5"
    assert len(service.sessions(OWNER)) == 1  # the refused ones left nothing behind


def test_the_default_host_name_and_user_come_from_the_settings():
    info = make(terminal_hostname="studio", terminal_user="ada").open(OWNER)
    assert (info.hostname, info.user, info.prompt) == ("studio", "ada", "[ada@studio:~]$ ")


def test_sessions_are_listed_oldest_first_and_found_by_id():
    clock = Clock()
    service = make(clock=clock)
    first = service.open(OWNER)
    clock.advance(5)
    second = service.open(OWNER)
    assert [s.id for s in service.sessions(OWNER)] == [first.id, second.id]
    assert service.get(OWNER, second.id).id == second.id


def test_closing_removes_the_session_and_closing_twice_is_an_error():
    service = make()
    info = service.open(OWNER)
    service.close(OWNER, info.id)
    with pytest.raises(SessionNotFoundError):
        service.get(OWNER, info.id)
    with pytest.raises(SessionNotFoundError):
        service.close(OWNER, info.id)


def test_a_session_belongs_to_its_owner_alone():
    service = make()
    mine = service.open("alice")
    assert service.sessions("bob") == ()
    for action in (
        lambda: service.get("bob", mine.id),
        lambda: service.close("bob", mine.id),
        lambda: service.history("bob", mine.id),
        lambda: run(service.execute("bob", mine.id, "ls")),
    ):
        with pytest.raises(SessionNotFoundError, match="no terminal session"):
            action()
    assert service.get("alice", mine.id).id == mine.id  # and nothing was touched


def test_two_sessions_share_nothing():
    async def body():
        service = make()
        a, b = service.open(OWNER), service.open(OWNER)
        await service.execute(OWNER, a.id, "touch only-here; export MINE=1; mkdir -p deep/dir")
        listing = await service.execute(OWNER, b.id, "ls; printenv MINE")
        return listing, service.history(OWNER, b.id)

    listing, history = run(body())
    assert listing.stdout == "README.txt\n" and listing.exit_code == 1  # no variable either
    assert [h.line for h in history] == ["ls; printenv MINE"]


# -- how many sessions, how long they live -----------------------------------------------------
def test_an_owner_may_have_only_so_many_sessions_and_closing_one_makes_room():
    service = make(terminal_max_sessions=2)
    first = service.open(OWNER)
    service.open(OWNER)
    with pytest.raises(SessionLimitError, match="already have 2 terminal sessions"):
        service.open(OWNER)
    service.open("someone-else")  # the limit is per owner
    service.close(OWNER, first.id)
    service.open(OWNER)


def test_the_session_limit_is_read_live():
    settings = SimpleNamespace(terminal_max_sessions=1)
    service = TerminalService(TerminalConfig(settings))
    service.open(OWNER)
    with pytest.raises(SessionLimitError):
        service.open(OWNER)
    settings.terminal_max_sessions = 2
    service.open(OWNER)


def test_a_session_idle_for_longer_than_the_ttl_is_forgotten():
    clock = Clock()
    service = make(clock=clock, terminal_session_ttl=60)
    info = service.open(OWNER)
    clock.advance(59)
    assert service.get(OWNER, info.id).id == info.id  # not yet
    clock.advance(61)
    with pytest.raises(SessionNotFoundError):
        service.get(OWNER, info.id)
    assert service.sessions(OWNER) == () and service.status().sessions == 0


def test_using_a_session_keeps_it_alive():
    async def body():
        clock = Clock()
        service = make(clock=clock, terminal_session_ttl=60)
        info = service.open(OWNER)
        for _ in range(5):
            clock.advance(50)  # always under the ttl since the last use
            await service.execute(OWNER, info.id, "true")
        return service.get(OWNER, info.id)

    assert run(body()).commands == 5


def test_expired_sessions_make_room_for_new_ones():
    clock = Clock()
    service = make(clock=clock, terminal_max_sessions=1, terminal_session_ttl=60)
    service.open(OWNER)
    clock.advance(61)
    assert service.open(OWNER).id == "s2"


def test_a_session_running_a_command_is_never_expired_under_it():
    async def body():
        clock, runner = Clock(), GatedRunner()
        service = make(runner=runner, clock=clock, terminal_session_ttl=60)
        info = service.open(OWNER)
        busy = asyncio.ensure_future(service.execute(OWNER, info.id, "nix eval --expr 1"))
        await runner.started.wait()
        clock.advance(10_000)  # far past the ttl, but the command is still running
        assert service.status().sessions == 1
        runner.gate.set()
        return (await busy).stdout

    assert run(body()) == "done\n"


# -- one command at a time ---------------------------------------------------------------------
def test_a_second_command_while_one_runs_is_refused_and_the_first_is_unharmed():
    async def body():
        runner = GatedRunner()
        service = make(runner=runner)
        info = service.open(OWNER)
        first = asyncio.ensure_future(service.execute(OWNER, info.id, "nix eval --expr 1"))
        await runner.started.wait()
        with pytest.raises(SessionBusyError, match="still running"):
            await service.execute(OWNER, info.id, "echo hi")
        other = service.open(OWNER)  # another session is free to work meanwhile
        assert (await service.execute(OWNER, other.id, "echo ok")).stdout == "ok\n"
        runner.gate.set()
        done = await first
        return done.stdout, (await service.execute(OWNER, info.id, "echo again")).stdout

    assert run(body()) == ("done\n", "again\n")


def test_a_cancelled_command_frees_the_session_for_the_next_one():
    async def body():
        runner = GatedRunner()
        service = make(runner=runner)
        info = service.open(OWNER)
        stuck = asyncio.ensure_future(service.execute(OWNER, info.id, "nix eval --expr 1"))
        await runner.started.wait()
        stuck.cancel()
        with pytest.raises(asyncio.CancelledError):
            await stuck
        return (await service.execute(OWNER, info.id, "echo free")).stdout

    assert run(body()) == "free\n"


# -- the answer to a command -------------------------------------------------------------------
def test_a_turn_has_the_output_status_prompt_and_timing_of_the_line():
    async def body():
        service = make()
        info = service.open(OWNER)
        await service.execute(OWNER, info.id, "mkdir work")
        return await service.execute(OWNER, info.id, "cd work && echo here")

    turn = run(body())
    assert isinstance(turn, Turn)
    assert turn.line == "cd work && echo here"
    assert (turn.stdout, turn.stderr, turn.exit_code) == ("here\n", "", 0)
    assert (turn.cwd, turn.prompt) == ("/home/demo/work", "[demo@nixos:~/work]$ ")
    assert turn.duration_ms >= 0 and turn.truncated is False and turn.ended is False
    assert turn.to_dict()["ok"] is True
    assert set(turn.to_dict()) >= {"line", "stdout", "stderr", "exit_code", "prompt", "cwd", "ok"}


def test_a_failing_line_is_a_turn_with_a_status_not_an_exception():
    async def body():
        service = make()
        info = service.open(OWNER)
        lines = ("nonesuch", "cat /nope", "echo a &")
        return [await service.execute(OWNER, info.id, line) for line in lines]

    unknown, missing, syntax = run(body())
    assert (unknown.exit_code, missing.exit_code, syntax.exit_code) == (127, 1, 2)
    assert all(t.to_dict()["ok"] is False for t in (unknown, missing, syntax))


def test_exit_ends_the_session_and_only_at_the_outermost_shell():
    async def body():
        service = make()
        info = service.open(OWNER)
        await service.execute(OWNER, info.id, "nix-shell -p hello")
        inner = await service.execute(OWNER, info.id, "exit")  # leaves the nix-shell only
        outer = await service.execute(OWNER, info.id, "exit")
        gone = None
        try:
            await service.execute(OWNER, info.id, "ls")
        except SessionNotFoundError as error:
            gone = error
        return inner.ended, outer.ended, gone, service.sessions(OWNER)

    inner, outer, gone, remaining = run(body())
    assert (inner, outer) == (False, True) and gone is not None and remaining == ()


# -- what a line may be ------------------------------------------------------------------------
def test_a_line_is_text_without_nul_and_within_the_byte_limit():
    async def body():
        service = make(terminal_max_line_bytes=10)
        info = service.open(OWNER)
        ok = await service.execute(OWNER, info.id, "echo 12345")  # exactly 10 bytes
        refusals = []
        for bad in ("echo 123456", "é" * 6, "a\x00b", None, 42):
            try:
                await service.execute(OWNER, info.id, bad)
            except InvalidCommandLineError as error:
                refusals.append(str(error))
        return ok.stdout, refusals, service.get(OWNER, info.id).commands

    stdout, refusals, count = run(body())
    assert stdout == "12345\n" and count == 1  # the refused lines were never run
    assert "11 bytes; the limit is 10" in refusals[0]
    assert "12 bytes" in refusals[1]  # the limit counts bytes, not characters
    assert "NUL" in refusals[2] and "must be text" in refusals[3] and "must be text" in refusals[4]


def test_the_line_limit_is_read_live():
    async def body():
        settings = SimpleNamespace(terminal_max_line_bytes=5)
        service = TerminalService(TerminalConfig(settings))
        info = service.open(OWNER)
        with pytest.raises(InvalidCommandLineError):
            await service.execute(OWNER, info.id, "echo hello")
        settings.terminal_max_line_bytes = 100
        return (await service.execute(OWNER, info.id, "echo hello")).stdout

    assert run(body()) == "hello\n"


def test_a_session_that_does_not_exist_is_reported_before_the_line_is_judged():
    with pytest.raises(SessionNotFoundError):
        run(make().execute(OWNER, "nope", "a\x00b"))


# -- how much output is kept ------------------------------------------------------------------
def test_output_beyond_the_limit_is_cut_and_the_turn_says_so():
    async def body():
        service = make(terminal_max_output_bytes=5)
        info = service.open(OWNER)
        return (
            await service.execute(OWNER, info.id, "echo 123456789"),
            await service.execute(OWNER, info.id, "echo 1234"),  # 5 bytes with its newline: fits
        )

    cut, fits = run(body())
    assert (cut.stdout, cut.truncated) == ("12345", True)
    assert (fits.stdout, fits.truncated) == ("1234\n", False)


def test_a_character_is_never_cut_in_half():
    async def body():
        service = make(terminal_max_output_bytes=3)
        info = service.open(OWNER)
        return await service.execute(OWNER, info.id, "echo ééé")  # two bytes each

    turn = run(body())
    assert (turn.stdout, turn.truncated) == ("é", True) and "\ufffd" not in turn.stdout


def test_standard_output_and_standard_error_are_each_kept_to_the_limit():
    async def body():
        service = make(terminal_max_output_bytes=10)
        info = service.open(OWNER)
        return await service.execute(OWNER, info.id, "echo 0123456789abc; cat /nope-nope-nope")

    turn = run(body())
    assert len(turn.stdout.encode()) <= 10 and len(turn.stderr.encode()) <= 10 and turn.truncated


@pytest.mark.parametrize(
    "text,limit,expected",
    [
        ("abc", 5, ("abc", False)),
        ("abc", 3, ("abc", False)),
        ("abcd", 3, ("abc", True)),
        ("éa", 2, ("é", True)),
        ("éa", 1, ("", True)),
        ("", 0, ("", False)),
        ("x", 0, ("", True)),
    ],
)
def test_clip_cuts_on_a_character_boundary_and_reports_whether_it_cut(text, limit, expected):
    assert clip(text, limit) == expected


# -- history -----------------------------------------------------------------------------------
def test_history_keeps_what_was_typed_in_order_with_each_status():
    async def body():
        service = make()
        info = service.open(OWNER)
        for line in ("echo one", "false", "nonesuch", "   ", ""):
            await service.execute(OWNER, info.id, line)
        return service.history(OWNER, info.id), service.get(OWNER, info.id).commands

    entries, count = run(body())
    assert [(e.number, e.line, e.exit_code) for e in entries] == [
        (1, "echo one", 0),
        (2, "false", 1),
        (3, "nonesuch", 127),
    ]
    assert count == 3  # blank lines are not commands


def test_history_can_be_limited_to_the_latest_few():
    async def body():
        service = make()
        info = service.open(OWNER)
        for number in range(5):
            await service.execute(OWNER, info.id, f"echo {number}")
        return [
            [e.line for e in service.history(OWNER, info.id, limit)] for limit in (None, 2, 99, 0)
        ]

    everything, last_two, too_many, none = run(body())
    assert len(everything) == 5 and last_two == ["echo 3", "echo 4"]
    assert too_many == everything and none == []


def test_history_is_bounded_and_a_smaller_size_trims_at_once():
    async def body():
        settings = SimpleNamespace(terminal_history_size=3)
        service = TerminalService(TerminalConfig(settings))
        info = service.open(OWNER)
        for number in range(6):
            await service.execute(OWNER, info.id, f"echo {number}")
        first = [e.line for e in service.history(OWNER, info.id)]
        settings.terminal_history_size = 1
        await service.execute(OWNER, info.id, "echo last")
        return first, [e.line for e in service.history(OWNER, info.id)]

    first, after = run(body())
    assert first == ["echo 3", "echo 4", "echo 5"] and after == ["echo last"]


def test_numbers_keep_counting_past_what_history_has_dropped():
    async def body():
        service = make(terminal_history_size=2)
        info = service.open(OWNER)
        for number in range(5):
            await service.execute(OWNER, info.id, f"echo {number}")
        return [e.number for e in service.history(OWNER, info.id)]

    assert run(body()) == [4, 5]


# -- the runner, which may arrive late ---------------------------------------------------------
def test_without_a_runner_everything_but_evaluation_works():
    async def body():
        service = make(runner=None)
        info = service.open(OWNER)
        fine = await service.execute(OWNER, info.id, "echo fine")
        refused = await service.execute(OWNER, info.id, "nix eval --expr 1")
        return fine.stdout, refused.stderr

    fine, refused = run(body())
    assert fine == "fine\n" and "not available in this terminal" in refused


def test_a_runner_connected_later_reaches_sessions_that_are_already_open():
    async def body():
        service = make(runner=None)
        info = service.open(OWNER)
        before = (await service.execute(OWNER, info.id, "nix eval --expr '1 + 1'")).exit_code
        service.use_runner(simulated_runner())
        after = await service.execute(OWNER, info.id, "nix eval --expr '1 + 1'")
        return before, after.stdout, service.status().eval_available

    assert run(body()) == (1, "2\n", True)


# -- status and the list of commands -----------------------------------------------------------
def test_status_counts_sessions_commands_and_packages_and_says_whether_evaluation_works():
    service = make(runner=simulated_runner())
    assert (service.status().sessions, service.status().max_sessions) == (0, 8)
    service.open(OWNER)
    status = service.status()
    assert (status.sessions, status.commands, status.packages) == (1, 36, 30)
    assert status.eval_available is True
    assert status.to_dict() == {
        "sessions": 1,
        "max_sessions": 8,
        "commands": 36,
        "packages": 30,
        "eval_available": True,
    }
    assert make(runner=None).status().eval_available is False
    off = make(runner=simulated_runner(), terminal_eval_enabled=False)
    assert off.status().eval_available is False


def test_the_list_of_commands_matches_the_registry():
    service = make()
    assert [c.name for c in service.commands()] == [c.name for c in builtin_registry().infos()]
    assert service.commands()[0].to_dict().keys() >= {"name", "group", "summary", "usage"}


def test_a_custom_package_set_can_be_used_even_one_with_nothing_in_it():
    service = TerminalService(TerminalConfig(None), universe=Universe(()))
    assert service.status().packages == 0

    async def body():
        info = service.open(OWNER)  # no C library: the machine simply starts with no base paths
        found = await service.execute(OWNER, info.id, "nix-env -qa hello")
        missing = await service.execute(OWNER, info.id, "nix-env -iA nixos.hello")
        return found.stdout, missing.exit_code

    assert run(body()) == ("", 1)


# -- what is logged -----------------------------------------------------------------------------
def test_sessions_and_commands_are_logged_but_never_what_was_typed():
    async def body():
        recorder = Recorder()
        service = make(logger=recorder)
        info = service.open(OWNER)
        await service.execute(OWNER, info.id, "echo super-secret-text")
        await service.execute(OWNER, info.id, "exit")
        return recorder.records

    records = run(body())
    messages = [message for _, message, _ in records]
    assert messages == [
        "terminal session opened",
        "terminal command",
        "terminal command",
        "terminal session ended",
    ]
    assert "super-secret-text" not in repr(records)
    command = next(f for _, m, f in records if m == "terminal command")
    assert command["exit_code"] == 0 and command["line_bytes"] == len("echo super-secret-text")
    assert records[-1][2]["reason"] == "ended by the user"


def test_an_idle_session_is_logged_as_ended_with_the_reason():
    recorder, clock = Recorder(), Clock()
    service = make(logger=recorder, clock=clock, terminal_session_ttl=10)
    service.open(OWNER)
    clock.advance(11)
    service.status()
    assert recorder.records[-1][1:] == (
        "terminal session ended",
        {"session": "s1", "owner": OWNER, "reason": "idle too long"},
    )


# -- names ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("good", ["a", "nixos", "lab-1", "dev_box", "X" * 32])
def test_a_plain_name_is_accepted(good):
    assert valid_name(good) == good


@pytest.mark.parametrize("bad", ["", " ", "a b", "x" * 33, "a/b", "é", "a;b"])
def test_anything_else_is_not_a_name(bad):
    with pytest.raises(ValueError):
        valid_name(bad)


# -- the connector and the engine --------------------------------------------------------------
def test_the_module_declares_what_it_provides_and_that_everything_else_is_optional():
    spec = TerminalApi.spec
    assert spec.provides == (TerminalProtocol,) and spec.requires == ()
    assert {p.__name__ for p in spec.optional} == {
        "TerminalSettings",
        "LoggerProtocol",
        "RunnerProtocol",
    }
    assert TerminalApi.sections == ((TerminalConfig, TerminalSettings),)
    keys = {s.key for s in TerminalConfig.specs()}
    assert len(keys) == 10 and all(key.startswith("terminal_") for key in keys)
    assert all(s.doc for s in TerminalConfig.specs())


def test_it_works_alone_with_no_engine_and_no_runner():
    api = TerminalApi(SimpleNamespace())
    info = api.service.open(OWNER)
    assert info.prompt == "[demo@nixos:~]$ " and api.service is api.service
    health = api.health()
    assert health.status is Status.OK
    assert dict(health.data) == {"sessions": 1, "commands": 36, "packages": 30, "eval": False}


def test_a_runner_connected_to_the_connector_later_is_picked_up():
    api = TerminalApi()
    service = api.service
    assert service.status().eval_available is False
    api.connect({RunnerProtocol: simulated_runner()})
    assert api.service is service and service.status().eval_available is True


def test_explicit_settings_beat_whatever_an_engine_offers():
    explicit = TerminalApi(SimpleNamespace(terminal_hostname="mine"))
    explicit.connect({TerminalSettings: SimpleNamespace(terminal_hostname="theirs")})
    assert explicit.service.open(OWNER).hostname == "mine"


def scenario(body, env=None, runner=True):
    environ = {"ARCHE_LOG_CONSOLE": "false", "ARCHE_RUNNER_MODE": "simulated", **(env or {})}
    settings_api = SettingsApi(sources=[EnvSource(environ=environ)])
    engine = standard(settings=settings_api)
    if runner:
        engine.use(RunnerApi(scripts=curated_scripts()))
    engine.use(TerminalApi())

    async def main():
        async with engine:
            return await body(engine.get(TerminalProtocol), engine, settings_api.settings)

    return asyncio.run(main())


def test_the_engine_starts_the_runner_before_the_terminal_and_reserves_ten_settings():
    settings_api = SettingsApi(sources=[EnvSource(environ={"ARCHE_LOG_CONSOLE": "false"})])
    engine = standard(settings=settings_api).use(TerminalApi()).use(RunnerApi())
    order = engine.wire().order
    assert order.index("nixstudio.runner") < order.index("nixstudio.terminal")
    keys = {s.key for s in settings_api.settings.specs() if s.key.startswith("terminal_")}
    assert len(keys) == 10


def test_evaluation_goes_through_the_real_runner_service():
    async def body(terminal, engine, settings):
        info = terminal.open(OWNER)
        value = await terminal.execute(OWNER, info.id, "nix eval --expr 'let x = 2; in x * 21'")
        drv = await terminal.execute(OWNER, info.id, "nix-instantiate -E 'derivation {}'")
        return value, drv

    value, drv = scenario(body)
    assert value.stdout == "42\n" and drv.stdout.startswith("/nix/store/")


def test_the_environment_configures_it_and_changes_apply_to_the_next_session():
    async def body(terminal, engine, settings):
        first = terminal.open(OWNER)
        settings.set("terminal_hostname", "changed")
        second = terminal.open(OWNER)
        with pytest.raises(ValueError, match="terminal_max_sessions"):
            settings.set("terminal_max_sessions", 0)
        return first.hostname, second.hostname

    assert scenario(body, {"ARCHE_TERMINAL_HOSTNAME": "from-env"}) == ("from-env", "changed")


def test_health_on_the_running_engine_reports_sessions_and_whether_evaluation_works():
    async def body(terminal, engine, settings):
        terminal.open(OWNER)
        return (await engine.health()).components["nixstudio.terminal"]

    health = scenario(body)
    assert health.status is Status.OK
    assert dict(health.data) == {"sessions": 1, "commands": 36, "packages": 30, "eval": True}
    without = scenario(body, runner=False)
    assert without.data["eval"] is False


def test_the_terminal_logs_under_its_own_name():
    from arche.logging import LoggerProtocol, MemorySink

    async def body(terminal, engine, settings):
        memory = MemorySink()
        engine.get(LoggerProtocol).add_sink(memory)
        terminal.open(OWNER)
        return [r for r in memory.records if r.logger == "arche.terminal"]

    records = scenario(body, {"ARCHE_LOG_LEVEL": "info"})
    assert [r.message for r in records] == ["terminal session opened"]
