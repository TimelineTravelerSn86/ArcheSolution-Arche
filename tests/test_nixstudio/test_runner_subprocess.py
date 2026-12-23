"""The real adapter, driven against a stand-in ``nix-instantiate`` script and real ``bash``."""

import asyncio
import json
import os
import stat
import sys
import time
from types import SimpleNamespace

import pytest

from nixstudio.runner import (
    CellKind,
    EvalMode,
    Limits,
    RunnerConfig,
    RunnerUnavailableError,
    RunRequest,
    SubprocessRunner,
    clean_environment,
)

SHIM = """#!{python}
import json, os, sys, time
args = sys.argv[1:]
expr = args[args.index("--expr") + 1] if "--expr" in args else ""
if expr == "argv":
    print(json.dumps(sys.argv[1:]))
elif expr == "env":
    print(json.dumps(dict(os.environ)))
elif expr == "cwd":
    print(os.getcwd())
elif expr == "sleep":
    time.sleep(60)
elif expr == "loud":
    sys.stdout.write("x" * 1_000_000)
elif expr == "fail":
    sys.stderr.write("error: boom\\n")
    sys.exit(3)
elif expr == "both":
    sys.stdout.write("to-out\\n")
    sys.stderr.write("to-err\\n")
else:
    print(expr)
"""


def make_shim(tmp_path):
    shim = tmp_path / "nix-instantiate"
    shim.write_text(SHIM.format(python=sys.executable))
    shim.chmod(shim.stat().st_mode | stat.S_IEXEC)
    return str(shim)


def runner_for(tmp_path, *, environ=None, **settings):
    values = {
        "runner_nix_instantiate": make_shim(tmp_path),
        "runner_nix_args": "",
        "runner_sandbox": "none",  # these tests are about the process, not its confinement
        **settings,
    }
    config = RunnerConfig(SimpleNamespace(**values))
    kwargs = {} if environ is None else {"environ": lambda: environ}
    return SubprocessRunner(config, **kwargs)


LIMITS = Limits(timeout=10.0, max_output_bytes=1_000_000)


def run(runner, request, limits=LIMITS):
    return asyncio.run(runner.run(request, limits))


def alive(pid):
    """Running, not merely a zombie (a killed orphan stays one until init reaps it)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:
        with open(f"/proc/{pid}/stat") as stat_file:
            return stat_file.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:  # no /proc (macOS): the signal check above is all we have
        return True


def wait_dead(pid, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if not alive(pid):
            return True
        time.sleep(0.02)
    return False


# -- what gets run -----------------------------------------------------------------------
def test_eval_cells_run_nix_instantiate_with_strict_eval_and_the_code_as_one_argument(tmp_path):
    runner = runner_for(tmp_path, runner_nix_args="--option restrict-eval true")
    result = run(runner, RunRequest("argv"))  # the shim echoes its own arguments for "argv"
    argv = json.loads(result.stdout)
    assert argv == ["--eval", "--strict", "--option", "restrict-eval", "true", "--expr", "argv"]
    assert result.ok and result.runner == "subprocess"


def test_json_output_and_instantiate_mode_change_the_flags(tmp_path):
    runner = runner_for(tmp_path)
    assert json.loads(run(runner, RunRequest("argv", json_output=True)).stdout) == [
        "--eval",
        "--strict",
        "--json",
        "--expr",
        "argv",
    ]
    assert json.loads(run(runner, RunRequest("argv", mode=EvalMode.INSTANTIATE)).stdout) == [
        "--expr",
        "argv",
    ]


def test_awkward_code_reaches_the_program_as_a_single_untouched_argument(tmp_path):
    runner = runner_for(tmp_path)
    code = 'let s = "it\'s $HOME && `date`"; in s  # ; rm -rf /'
    assert run(runner, RunRequest(code)).stdout.strip() == code  # no shell ever sees it


def test_the_displayed_command_names_the_program_and_flags_but_never_contains_the_code(tmp_path):
    runner = runner_for(tmp_path, runner_nix_args="--option restrict-eval true")
    result = run(runner, RunRequest("secret-looking-code"))
    assert result.command.endswith("--eval --strict --option restrict-eval true --expr <code>")
    assert "secret-looking-code" not in result.command


def test_stdout_stderr_and_exit_code_are_kept_apart(tmp_path):
    runner = runner_for(tmp_path)
    both = run(runner, RunRequest("both"))
    assert (both.stdout, both.stderr, both.exit_code, both.ok) == ("to-out\n", "to-err\n", 0, True)
    failed = run(runner, RunRequest("fail"))
    assert (failed.stdout, failed.stderr, failed.exit_code, failed.ok) == (
        "",
        "error: boom\n",
        3,
        False,
    )
    assert failed.duration_ms > 0 and not failed.timed_out


def test_bash_cells_run_bash_without_profile_files_and_report_the_exit_code(tmp_path):
    runner = runner_for(tmp_path)
    result = run(runner, RunRequest("echo out; echo err >&2; exit 5", CellKind.BASH))
    assert (result.stdout, result.stderr, result.exit_code) == ("out\n", "err\n", 5)
    assert result.command == "bash -c <code>"


def test_invalid_utf8_output_is_decoded_with_replacement_not_an_error(tmp_path):
    result = run(runner_for(tmp_path), RunRequest(r"printf 'ok\xff'", CellKind.BASH))
    assert result.stdout == "ok\ufffd" and result.ok


# -- containment -------------------------------------------------------------------------
def test_the_child_sees_only_an_allow_listed_environment(tmp_path):
    server_env = {
        "PATH": os.environ.get("PATH", ""),
        "NIX_PATH": "nixpkgs=/nix/store/x",
        "LANG": "C.UTF-8",
        "DATABASE_URL": "postgresql://u:hunter2@db/app",
        "AWS_SECRET_ACCESS_KEY": "topsecret",
        "ARCHE_REDIS_URL": "redis://:pw@h/0",
    }
    seen = json.loads(run(runner_for(tmp_path, environ=server_env), RunRequest("env")).stdout)
    assert set(seen) >= {"PATH", "NIX_PATH", "LANG", "HOME"}
    assert not {"DATABASE_URL", "AWS_SECRET_ACCESS_KEY", "ARCHE_REDIS_URL"} & set(seen)
    assert "hunter2" not in json.dumps(seen) and "topsecret" not in json.dumps(seen)


def test_clean_environment_rules():
    kept = clean_environment(
        {"PATH": "/bin", "NIX_REMOTE": "daemon", "SECRET": "x", "HOME": "/real"}, "/tmp/h"
    )
    assert kept == {"PATH": "/bin", "NIX_REMOTE": "daemon", "HOME": "/tmp/h"}


def test_each_run_gets_its_own_empty_directory_that_is_removed_afterwards(tmp_path):
    runner = runner_for(tmp_path)
    first = run(runner, RunRequest("cwd")).stdout.strip()
    second = run(runner, RunRequest("cwd")).stdout.strip()
    assert first != second and "nixstudio-run-" in first
    assert not os.path.exists(first) and not os.path.exists(second)


def test_home_is_the_throwaway_directory_too(tmp_path):
    seen = json.loads(run(runner_for(tmp_path), RunRequest("env")).stdout)
    assert "nixstudio-run-" in seen["HOME"]


# -- limits ------------------------------------------------------------------------------
def test_a_cell_that_overruns_is_killed_and_reported_as_timed_out(tmp_path, monkeypatch):
    from nixstudio.runner import subprocess_runner

    # A huge drain grace makes "killed at the deadline" distinguishable from "killed later, by
    # the straggler clean-up": the second would take at least this long.
    monkeypatch.setattr(subprocess_runner, "_DRAIN_GRACE", 5.0)
    started = time.monotonic()
    result = run(runner_for(tmp_path), RunRequest("sleep"), Limits(0.3, 1000))
    assert result.timed_out and not result.ok and result.exit_code == -9
    assert time.monotonic() - started < 3


def test_a_timeout_kills_the_whole_process_group_not_just_the_shell(tmp_path):
    pids = tmp_path / "pids"
    code = f"echo $$ > {pids}.shell; sleep 60 & echo $! > {pids}.child; wait"
    result = run(runner_for(tmp_path), RunRequest(code, CellKind.BASH), Limits(0.4, 1000))
    assert result.timed_out
    shell, child = (int((tmp_path / f"pids.{n}").read_text()) for n in ("shell", "child"))
    assert wait_dead(shell) and wait_dead(child)


def test_cancelling_the_run_kills_the_child_too(tmp_path):
    pidfile = tmp_path / "pid"

    async def scenario():
        runner = runner_for(tmp_path)
        task = asyncio.ensure_future(
            runner.run(RunRequest(f"echo $$ > {pidfile}; sleep 60", CellKind.BASH), LIMITS)
        )
        for _ in range(200):
            await asyncio.sleep(0.01)
            if pidfile.exists() and pidfile.read_text().strip():
                break
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert wait_dead(int(pidfile.read_text()))


def test_output_beyond_the_cap_is_dropped_and_flagged_without_stalling_the_child(tmp_path):
    started = time.monotonic()
    result = run(runner_for(tmp_path), RunRequest("loud"), Limits(10, 1000))
    assert len(result.stdout) == 1000 and result.truncated and result.ok
    assert time.monotonic() - started < 5


def test_a_background_process_holding_the_pipes_cannot_hang_the_run(tmp_path, monkeypatch):
    """asyncio's wait() only returns once every pipe is closed, so a finished cell whose child
    still holds them used to look like it ran until the timeout. That happened in ~1 run in 3,
    hence the repeats: this must fail reliably if the bug returns."""
    from nixstudio.runner import subprocess_runner

    monkeypatch.setattr(subprocess_runner, "_DRAIN_GRACE", 0.2)
    runner = runner_for(tmp_path)
    for attempt in range(10):
        pidfile = tmp_path / f"bg{attempt}"
        code = f"sleep 60 & echo $! > {pidfile}; echo done"
        started = time.monotonic()
        result = run(runner, RunRequest(code, CellKind.BASH), Limits(8, 1000))
        assert result.stdout == "done\n" and result.ok and not result.timed_out, result
        assert time.monotonic() - started < 3  # a short grace, never the 8 second timeout
        assert wait_dead(int(pidfile.read_text()))  # and the straggler was cleaned up


def test_concurrent_runs_do_not_interfere(tmp_path):
    runner = runner_for(tmp_path)

    async def many():
        requests = [RunRequest(f"echo cell-{n}", CellKind.BASH) for n in range(8)]
        return await asyncio.gather(*(runner.run(r, LIMITS) for r in requests))

    results = asyncio.run(many())
    assert [r.stdout for r in results] == [f"cell-{n}\n" for n in range(8)]


# -- availability and misconfiguration ---------------------------------------------------
def test_a_missing_program_is_reported_clearly_not_as_a_crash(tmp_path):
    runner = SubprocessRunner(
        RunnerConfig(SimpleNamespace(runner_nix_instantiate="definitely-not-installed-xyz"))
    )
    assert not runner.available(CellKind.NIX)
    with pytest.raises(RunnerUnavailableError, match="definitely-not-installed-xyz"):
        run(runner, RunRequest("1"))


def test_availability_is_per_kind_and_follows_the_settings(tmp_path):
    settings = SimpleNamespace(
        runner_nix_instantiate=make_shim(tmp_path),
        runner_bash_binary="nope-bash",
        runner_sandbox="none",
    )
    runner = SubprocessRunner(RunnerConfig(settings))
    assert runner.available(CellKind.NIX) and not runner.available(CellKind.BASH)
    settings.runner_bash_binary = "bash"
    assert runner.available(CellKind.BASH)


def test_malformed_extra_arguments_are_a_configuration_error(tmp_path):
    runner = runner_for(tmp_path, runner_nix_args="--option 'unclosed")
    with pytest.raises(RunnerUnavailableError, match="runner_nix_args"):
        run(runner, RunRequest("1"))


def test_a_file_that_is_not_executable_is_unavailable_not_a_crash(tmp_path):
    plain = tmp_path / "nix-instantiate"
    plain.write_text("not a program")
    runner = SubprocessRunner(RunnerConfig(SimpleNamespace(runner_nix_instantiate=str(plain))))
    assert not runner.available(CellKind.NIX)
