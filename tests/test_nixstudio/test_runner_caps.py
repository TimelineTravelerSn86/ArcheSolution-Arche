"""Resource caps for one cell: the pure parts, then real processes under real limits (Linux)."""

import asyncio
import json
import shutil
import signal
import stat
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from nixstudio.runner import (
    CellKind,
    Execution,
    Limits,
    RunnerConfig,
    RunRequest,
    SubprocessRunner,
    confine,
)
from nixstudio.runner.confine import Caps

MIB = 1024 * 1024
linux_only = pytest.mark.skipif(not confine.SUPPORTED, reason="resource caps need Linux")

SHIM = """#!{python}
import sys
args = sys.argv[1:]
expr = args[args.index("--expr") + 1] if "--expr" in args else ""
if expr.startswith("alloc:"):
    block = bytearray(int(expr[6:]) * 1024 * 1024)
    print("allocated", len(block) // (1024 * 1024), "MiB")
elif expr == "spin":
    while True:
        pass
else:
    print(expr)
"""


def runner_for(tmp_path):
    shim = tmp_path / "nix-instantiate"
    shim.write_text(SHIM.format(python=sys.executable))
    shim.chmod(shim.stat().st_mode | stat.S_IEXEC)
    values = {"runner_nix_instantiate": str(shim), "runner_nix_args": "", "runner_sandbox": "none"}
    return SubprocessRunner(RunnerConfig(SimpleNamespace(**values)))


def run(runner, request, limits):
    return asyncio.run(runner.run(request, limits))


def bash(tmp_path, code, **caps):
    limits = Limits(10.0, 100_000, **caps)
    return run(runner_for(tmp_path), RunRequest(code, CellKind.BASH), limits)


# -- the pure parts ----------------------------------------------------------------------
def test_core_dumps_are_always_off_and_every_other_cap_only_when_asked_for():
    assert Caps().rlimits() == [("RLIMIT_CORE", 0, 0)]
    caps = Caps(memory_bytes=512 * MIB, cpu_seconds=7, file_bytes=MIB)
    assert caps.rlimits() == [
        ("RLIMIT_CORE", 0, 0),
        ("RLIMIT_AS", 512 * MIB, 512 * MIB),
        ("RLIMIT_CPU", 7, 8),  # SIGXCPU at 7 s, SIGKILL a second later
        ("RLIMIT_FSIZE", MIB, MIB),
    ]


def test_caps_are_read_from_the_resolved_limits():
    limits = Limits(5.0, 10, max_memory_bytes=3, max_cpu_seconds=4, max_file_bytes=5)
    assert Caps.of(limits) == Caps(3, 4, 5)
    assert Caps.of(Limits(5.0, 10)) == Caps()


@linux_only
def test_the_program_is_started_through_the_launcher_with_its_own_argv_after_the_limits():
    argv = confine.wrap(["/bin/echo", "hi there"], Caps(cpu_seconds=2))
    assert argv[:4] == [sys.executable, "-I", "-S", "-c"]
    assert json.loads(argv[5]) == [["RLIMIT_CORE", 0, 0], ["RLIMIT_CPU", 2, 3]]
    assert argv[6:] == ["/bin/echo", "hi there"]


def test_nothing_is_wrapped_where_the_caps_cannot_be_enforced(monkeypatch):
    monkeypatch.setattr(confine, "SUPPORTED", False)
    assert confine.wrap(["/bin/echo", "x"], Caps(memory_bytes=MIB)) == ["/bin/echo", "x"]
    environ = {}
    confine.adjust_environment(environ, Caps(memory_bytes=MIB))
    assert environ == {}
    assert confine.explain(-signal.SIGXCPU if hasattr(signal, "SIGXCPU") else -24, Caps()) == ""


@linux_only
def test_a_memory_cap_limits_arenas_unless_the_operator_chose_otherwise():
    environ = {}
    confine.adjust_environment(environ, Caps(memory_bytes=MIB))
    assert environ == {"MALLOC_ARENA_MAX": "2"}
    chosen = {"MALLOC_ARENA_MAX": "8"}
    confine.adjust_environment(chosen, Caps(memory_bytes=MIB))
    assert chosen == {"MALLOC_ARENA_MAX": "8"}
    untouched = {}
    confine.adjust_environment(untouched, Caps(cpu_seconds=3))
    assert untouched == {}


@linux_only
def test_only_the_two_cap_signals_are_explained():
    caps = Caps(cpu_seconds=9, file_bytes=3 * MIB)
    assert "9 s of CPU time" in confine.explain(-signal.SIGXCPU, caps)
    assert "larger than 3 MiB" in confine.explain(-signal.SIGXFSZ, caps)
    for other in (None, 0, 1, 3, 137, -signal.SIGKILL, -signal.SIGSEGV):
        assert confine.explain(other, caps) == ""
    assert {signal.SIGXCPU, signal.SIGXFSZ} == confine.CAP_SIGNALS


def test_an_execution_knows_which_signal_ended_it():
    assert Execution("subprocess", "c", exit_code=-24).signal == 24
    for code in (0, 1, 125, None):
        assert Execution("subprocess", "c", exit_code=code).signal is None
    assert "signal" not in Execution("subprocess", "c", exit_code=-24).to_dict()


# -- real processes ----------------------------------------------------------------------
@linux_only
def test_the_limits_are_really_set_in_the_process_the_cell_runs_in(tmp_path):
    result = bash(
        tmp_path,
        "ulimit -c; ulimit -v; ulimit -t; ulimit -f",
        max_memory_bytes=256 * MIB,
        max_cpu_seconds=7,
        max_file_bytes=2 * MIB,
    )
    assert result.ok, result
    core, memory, cpu, size = result.stdout.split()
    assert (core, memory, cpu) == ("0", str(256 * 1024), "7")  # ulimit -v is in KiB
    assert size == str(2 * 1024)  # ulimit -f counts 1 KiB blocks


@linux_only
def test_without_caps_only_core_dumps_are_off(tmp_path):
    result = bash(tmp_path, "ulimit -c; ulimit -v; ulimit -t; ulimit -f")
    assert result.stdout.split() == ["0", "unlimited", "unlimited", "unlimited"]


@linux_only
def test_a_limit_is_never_raised_above_what_the_server_itself_has(tmp_path):
    bash_path = shutil.which("bash")
    inner = confine.wrap([bash_path, "-c", "ulimit -v"], Caps(memory_bytes=900 * MIB))
    done = subprocess.run(
        [bash_path, "-c", 'ulimit -v 400000; exec "$@"', "x", *inner],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert done.stdout.split() == ["400000"], done  # clamped to the ceiling, not 900 MiB


@linux_only
def test_a_limit_that_cannot_be_applied_stops_the_cell_instead_of_running_it_uncapped():
    argv = [sys.executable, "-I", "-S", "-c", confine._LAUNCHER, '[["RLIMIT_NOPE", 1, 1]]', "true"]
    done = subprocess.run(argv, capture_output=True, text=True, timeout=20, check=False)
    assert done.returncode == confine.LAUNCH_FAILED
    assert "cannot apply the resource limits" in done.stderr


@linux_only
def test_a_cell_that_allocates_past_the_memory_cap_fails_in_its_own_process(tmp_path):
    runner = runner_for(tmp_path)
    limits = Limits(20.0, 100_000, max_memory_bytes=512 * MIB)
    fine = run(runner, RunRequest("alloc:50"), limits)
    assert fine.ok and fine.stdout == "allocated 50 MiB\n", fine
    greedy = run(runner, RunRequest("alloc:2000"), limits)
    assert not greedy.ok and not greedy.timed_out
    assert "MemoryError" in greedy.stderr


@linux_only
def test_a_cell_that_burns_cpu_is_stopped_by_the_cpu_cap_long_before_the_timeout(tmp_path):
    started = time.monotonic()
    result = run(runner_for(tmp_path), RunRequest("spin"), Limits(30.0, 100_000, max_cpu_seconds=1))
    assert time.monotonic() - started < 10
    assert result.exit_code == -signal.SIGXCPU and result.signal == signal.SIGXCPU
    assert not result.timed_out and not result.ok
    assert result.stderr == (
        "nixstudio: stopped, the cell used more than 1 s of CPU time (setting runner_cpu_factor)\n"
    )


@linux_only
def test_the_wall_clock_timeout_still_applies_when_the_cell_sleeps_instead_of_computing(tmp_path):
    result = run(
        runner_for(tmp_path),
        RunRequest("sleep 30", CellKind.BASH),
        Limits(0.5, 1000, max_cpu_seconds=60),
    )
    assert result.timed_out


@linux_only
def test_a_cell_that_writes_a_huge_file_is_stopped_and_told_why(tmp_path):
    result = bash(tmp_path, "exec head -c 6000000 /dev/zero > big", max_file_bytes=2 * MIB)
    assert result.exit_code == -signal.SIGXFSZ and not result.ok
    assert result.stderr.endswith("larger than 2 MiB (setting runner_file_limit_mb)\n")


@linux_only
def test_the_explanation_starts_on_its_own_line_and_reaches_live_listeners(tmp_path):
    seen = []
    runner = runner_for(tmp_path)
    limits = Limits(10.0, 100_000, max_file_bytes=MIB)
    code = "printf 'partial'; printf partial >&2; exec head -c 3000000 /dev/zero > big"
    result = asyncio.run(
        runner.run_live(RunRequest(code, CellKind.BASH), limits, lambda s, x: seen.append((s, x)))
    )
    assert result.stderr == (
        "partial\nnixstudio: stopped, the cell tried to write a file larger than 1 MiB "
        "(setting runner_file_limit_mb)\n"
    )
    assert seen[-1][0] == "stderr" and seen[-1][1].startswith("nixstudio: stopped")


@linux_only
def test_many_capped_cells_can_start_at_the_same_time(tmp_path):
    runner = runner_for(tmp_path)
    limits = Limits(20.0, 100_000, max_memory_bytes=512 * MIB, max_cpu_seconds=20)

    async def many():
        return await asyncio.gather(*(runner.run(RunRequest(f"n{i}"), limits) for i in range(12)))

    results = asyncio.run(many())
    assert [r.stdout for r in results] == [f"n{i}\n" for i in range(12)]


@linux_only
def test_the_signals_python_ignores_for_itself_are_not_ignored_by_the_cell(tmp_path):
    result = bash(tmp_path, 'yes | head -n 1; echo "${PIPESTATUS[0]}"', max_cpu_seconds=20)
    assert result.stdout == "y\n141\n" and result.stderr == ""  # killed by SIGPIPE, as usual
    assert bash(tmp_path, 'yes | head -n 1; echo "${PIPESTATUS[0]}"').stdout == "y\n141\n"
