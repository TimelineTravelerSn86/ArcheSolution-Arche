"""Confining bash cells with bubblewrap.

Most of this runs everywhere: the command line that is built, the decision about whether a
sandbox can be had, and the runner's behaviour around it, with a stand-in ``bwrap`` that records
what it was asked and then runs the program. The last section runs real bubblewrap and only
where it works (it needs the tool and permission to create user namespaces)."""

import asyncio
import json
import os
import pathlib
import shutil
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from nixstudio.runner import (
    CellKind,
    Limits,
    RunnerConfig,
    RunnerService,
    RunnerUnavailableError,
    RunRequest,
    SimulatedRunner,
    SubprocessRunner,
    confine,
    sandbox,
)
from nixstudio.runner.sandbox import Bubblewrap, Verdict

MIB = 1024 * 1024
linux_only = pytest.mark.skipif(not confine.SUPPORTED, reason="needs Linux")
BASH = shutil.which("bash")


# -- the command line -----------------------------------------------------------------------
def test_the_command_line_isolates_and_binds_only_what_a_program_needs():
    argv = Bubblewrap("/usr/bin/bwrap").command(["/bin/bash", "-c", "echo hi"], "/tmp/run-1")
    assert argv[0] == "/usr/bin/bwrap" and argv[-4:] == ["--", "/bin/bash", "-c", "echo hi"][-4:]
    flags = argv[1 : argv.index("--")]
    for wanted in (
        "--die-with-parent",
        "--new-session",
        "--unshare-user",
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
        "--unshare-net",
    ):
        assert wanted in flags
    assert flags[flags.index("--cap-drop") + 1] == "ALL"
    assert flags[flags.index("--proc") : flags.index("--proc") + 2] == ["--proc", "/proc"]
    assert flags[flags.index("--tmpfs") : flags.index("--tmpfs") + 2] == ["--tmpfs", "/tmp"]
    # the system is read-only, and each directory is optional: not every system has /nix
    for path in sandbox.SYSTEM_DIRS + sandbox.SYSTEM_FILES:
        at = flags.index(path)
        assert flags[at - 1] == "--ro-bind-try" and flags[at + 1] == path
    # the one writable folder is bound at its own path, and is where the cell starts
    at = flags.index("--bind")
    assert flags[at : at + 3] == ["--bind", "/tmp/run-1", "/tmp/run-1"]
    assert flags[flags.index("--chdir") + 1] == "/tmp/run-1"


def test_the_network_is_cut_unless_the_operator_allows_it():
    shut = Bubblewrap("bwrap", network=False).command(["x"], "/w")
    open_ = Bubblewrap("bwrap", network=True).command(["x"], "/w")
    assert "--unshare-net" in shut and "--unshare-net" not in open_


def test_nothing_of_the_servers_is_bound():
    argv = " ".join(Bubblewrap("bwrap").command(["x"], "/w"))
    for private in ("/home", "/root", "/data", "/var", "/etc/passwd", "/etc/shadow", ".env"):
        assert private not in argv


# -- deciding whether a sandbox can be had --------------------------------------------------
def fake_run(returncode=0, stderr="", boom=None):
    def run(argv, **options):
        if boom:
            raise boom
        return subprocess.CompletedProcess(argv, returncode, "", stderr)

    return run


def decide(mode="bubblewrap", binary="bwrap", *, found="/usr/bin/bwrap", bash="/bin/bash", **kw):
    which = (lambda name: found) if found else (lambda name: None)
    return sandbox.resolve(mode, binary, network=False, bash=bash, which=which, **kw)


def test_the_operator_can_choose_no_sandbox_and_nothing_is_tried():
    verdict = decide("none", found=None, run=fake_run(boom=AssertionError("must not run")))
    assert verdict == Verdict(sandbox.OFF) and verdict.usable and verdict.sandbox is None


def test_a_sandbox_that_starts_is_used():
    verdict = decide(run=fake_run())
    assert verdict.state == sandbox.BUBBLEWRAP and verdict.usable
    assert verdict.sandbox == Bubblewrap("/usr/bin/bwrap", False)


def test_a_missing_tool_means_no_sandbox_and_says_what_to_do():
    verdict = decide(found=None, run=fake_run())
    assert verdict.state == sandbox.UNAVAILABLE and not verdict.usable
    assert "'bwrap'" in verdict.reason and "runner_sandbox = none" in verdict.reason


def test_a_tool_that_exists_but_is_not_allowed_to_work_is_found_out_now_not_on_a_visitors_cell():
    complaint = "bwrap: No permissions to create new namespace, likely because the kernel does not"
    verdict = decide(run=fake_run(1, f"\n{complaint}\nsecond line\n"))
    assert verdict.state == sandbox.UNAVAILABLE
    assert verdict.reason == f"bubblewrap does not work here: {complaint}"


def test_a_tool_that_cannot_even_be_started_is_unavailable_too():
    for boom in (PermissionError("denied"), subprocess.TimeoutExpired("bwrap", 10)):
        verdict = decide(run=fake_run(boom=boom))
        assert verdict.state == sandbox.UNAVAILABLE and "could not be started" in verdict.reason


def test_without_bash_there_is_nothing_to_confine():
    assert decide(bash=None, run=fake_run()).reason == "bash was not found"


def test_the_probe_runs_the_same_command_line_a_cell_will_get():
    seen = []

    def run(argv, **options):
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    decide(run=run)
    probe = seen[0]
    assert probe[0] == "/usr/bin/bwrap" and probe[-3:] == ["/bin/bash", "-c", "exit 0"]
    assert "--unshare-net" in probe and "--cap-drop" in probe


# -- the runner, with a stand-in bwrap ------------------------------------------------------
STAND_IN = """#!{python}
import json, subprocess, sys
args = sys.argv[1:]
with open({log!r}, "a") as log:
    log.write(json.dumps(args) + "\\n")
program = args[args.index("--") + 1:]
done = subprocess.run(program)
# what bubblewrap does: a child killed by a signal is reported as 128 plus the signal
sys.exit(128 - done.returncode if done.returncode < 0 else done.returncode)
"""


def make_tool(tmp_path, body, name="bwrap"):
    tool = tmp_path / name
    tool.write_text(body)
    tool.chmod(tool.stat().st_mode | stat.S_IEXEC)
    return str(tool)


def stand_in(tmp_path):
    log = tmp_path / "bwrap.log"
    tool = make_tool(tmp_path, STAND_IN.format(python=sys.executable, log=str(log)))

    def invocations():
        lines = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
        return [args for args in lines if args[-2:] != ["-c", "exit 0"]]  # not the probe

    return tool, invocations


NIX_SHIM = "#!/bin/sh\necho evaluated\n"


def runner_with(tmp_path, tool, **settings):
    nix = make_tool(tmp_path, NIX_SHIM, "nix-instantiate")
    values = {
        "runner_nix_instantiate": nix,
        "runner_nix_args": "",
        "runner_bwrap_binary": tool,
        **settings,
    }
    return SubprocessRunner(RunnerConfig(SimpleNamespace(**values)))


def go(runner, code, kind=CellKind.BASH, **caps):
    return asyncio.run(runner.run(RunRequest(code, kind), Limits(10.0, 100_000, **caps)))


@linux_only
def test_a_bash_cell_runs_inside_the_sandbox_and_a_nix_cell_does_not(tmp_path):
    tool, invocations = stand_in(tmp_path)
    runner = runner_with(tmp_path, tool)
    bash = go(runner, "echo $((6 * 7))")
    assert bash.ok and bash.stdout == "42\n"
    (args,) = invocations()
    assert "--unshare-net" in args and args[args.index("--") + 1 :][-3:-1] == ["--norc", "-c"]
    folder = args[args.index("--chdir") + 1]
    assert args[args.index("--bind") + 1 : args.index("--bind") + 3] == [folder, folder]
    nix = go(runner, "1 + 1", CellKind.NIX)
    assert nix.ok and nix.stdout == "evaluated\n"
    assert len(invocations()) == 1  # Nix evaluation has its own confinement and is left alone


@linux_only
def test_the_caps_still_apply_to_what_runs_inside_the_sandbox(tmp_path):
    tool, _ = stand_in(tmp_path)
    runner = runner_with(tmp_path, tool)
    result = go(runner, "ulimit -v; ulimit -t", max_memory_bytes=256 * MIB, max_cpu_seconds=7)
    assert result.stdout.split() == [str(256 * 1024), "7"]


@linux_only
def test_a_cap_signal_is_recognised_through_the_sandbox_exit_code(tmp_path):
    tool, _ = stand_in(tmp_path)
    runner = runner_with(tmp_path, tool)
    result = go(runner, "while :; do :; done", max_cpu_seconds=1)
    assert result.exit_code == 128 + signal.SIGXCPU  # what bubblewrap reports
    assert (
        result.stderr.endswith("(setting runner_cpu_factor)\n")
        and "1 s of CPU time" in result.stderr
    )


def test_a_plain_exit_status_near_a_signal_number_is_left_alone_without_a_sandbox():
    assert confine.cap_signal(152) is None and confine.cap_signal(152, sandboxed=True) == 24
    assert (
        confine.cap_signal(153, sandboxed=True) == 25
        and confine.cap_signal(130, sandboxed=True) is None
    )
    assert confine.cap_signal(-24) == 24 and confine.cap_signal(0, sandboxed=True) is None
    assert confine.explain(152, confine.Caps(cpu_seconds=3)) == ""
    assert "3 s of CPU time" in confine.explain(152, confine.Caps(cpu_seconds=3), sandboxed=True)


@linux_only
def test_without_a_working_sandbox_bash_cells_do_not_run_and_nix_cells_still_do(tmp_path):
    broken = make_tool(tmp_path, "#!/bin/sh\necho 'bwrap: no user namespaces here' >&2\nexit 1\n")
    runner = runner_with(tmp_path, broken)
    assert not runner.available(CellKind.BASH) and runner.available(CellKind.NIX)
    assert runner.sandbox_status() == "unavailable"
    assert "bash cells need a sandbox" in runner.why_not(CellKind.BASH)
    assert "no user namespaces here" in runner.why_not(CellKind.BASH)
    with pytest.raises(RunnerUnavailableError, match="no user namespaces here"):
        go(runner, "echo should-not-run")
    assert go(runner, "1", CellKind.NIX).ok


@linux_only
def test_a_missing_tool_is_reported_not_papered_over(tmp_path):
    runner = runner_with(tmp_path, "definitely-not-installed-bwrap")
    assert not runner.available(CellKind.BASH)
    assert "was not found" in runner.why_not(CellKind.BASH)


@linux_only
def test_choosing_none_runs_bash_unconfined_exactly_as_before(tmp_path):
    tool, invocations = stand_in(tmp_path)
    runner = runner_with(tmp_path, tool, runner_sandbox="none")
    assert runner.available(CellKind.BASH) and runner.sandbox_status() == "off"
    assert go(runner, "echo plain").stdout == "plain\n"
    assert invocations() == []  # the stand-in was never involved


@linux_only
def test_the_decision_follows_a_changed_setting_for_the_next_cell(tmp_path):
    tool, invocations = stand_in(tmp_path)
    settings = SimpleNamespace(
        runner_nix_instantiate="true", runner_bwrap_binary=tool, runner_sandbox="bubblewrap"
    )
    runner = SubprocessRunner(RunnerConfig(settings))
    assert runner.sandbox_status() == "bubblewrap"
    settings.runner_sandbox = "none"
    assert runner.sandbox_status() == "off"
    settings.runner_bwrap_binary = "gone"
    settings.runner_sandbox = "bubblewrap"
    assert runner.sandbox_status() == "unavailable"


@linux_only
def test_the_network_setting_reaches_the_command_line(tmp_path):
    tool, invocations = stand_in(tmp_path)
    go(runner_with(tmp_path, tool, runner_sandbox_network=True), "true")
    (args,) = invocations()
    assert "--unshare-net" not in args


# -- the service around it ------------------------------------------------------------------
class Log:
    def __init__(self):
        self.records = []

    def __getattr__(self, level):
        return lambda message, *a, **fields: self.records.append((level, message, fields))


def service_over(runner, **settings):
    values = {"runner_bash_enabled": True, "runner_mode": "subprocess", **settings}
    config = RunnerConfig(SimpleNamespace(**values))
    log = Log()
    return RunnerService(
        config, {"simulated": SimulatedRunner(), "subprocess": runner}, logger=log
    ), log


@linux_only
def test_the_status_says_how_bash_is_confined(tmp_path):
    tool, _ = stand_in(tmp_path)
    service, _ = service_over(runner_with(tmp_path, tool))
    assert (
        service.status().sandbox == "bubblewrap"
        and service.status().to_dict()["sandbox"] == "bubblewrap"
    )
    broken = make_tool(tmp_path, "#!/bin/sh\nexit 1\n", "broken")
    service, _ = service_over(runner_with(tmp_path, broken))
    assert service.status().sandbox == "unavailable"


@linux_only
def test_a_refused_bash_cell_says_why_instead_of_blaming_a_missing_program(tmp_path):
    broken = make_tool(tmp_path, "#!/bin/sh\necho 'bwrap: nope' >&2\nexit 1\n", "broken")
    service, _ = service_over(runner_with(tmp_path, broken))
    with pytest.raises(RunnerUnavailableError, match=r"bash cells need a sandbox.*bwrap: nope"):
        asyncio.run(service.run(RunRequest("echo hi", CellKind.BASH)))


@linux_only
def test_start_up_warns_when_bash_is_on_but_cannot_run_and_when_it_runs_unconfined(tmp_path):
    broken = make_tool(tmp_path, "#!/bin/sh\nexit 1\n", "broken")
    service, log = service_over(runner_with(tmp_path, broken))
    service.announce()
    assert ("warning", "bash cells are enabled but cannot run") in [
        (lv, m) for lv, m, _ in log.records
    ]
    service, log = service_over(
        runner_with(tmp_path, broken, runner_sandbox="none"), runner_sandbox="none"
    )
    service.announce()
    assert "bash cells are enabled and NOT confined (runner_sandbox = none)" in [
        m for _, m, _ in log.records
    ]
    quiet, log = service_over(
        runner_with(tmp_path, stand_in(tmp_path)[0]), runner_bash_enabled=False
    )
    quiet.announce()
    assert not [r for r in log.records if r[0] == "warning"]


# -- real bubblewrap, where it works --------------------------------------------------------
def real_verdict():
    return sandbox.resolve("bubblewrap", "bwrap", network=False, bash=BASH)


needs_bwrap = pytest.mark.skipif(
    not (confine.SUPPORTED and BASH and shutil.which("bwrap") and real_verdict().usable),
    reason="needs bubblewrap and permission to create user namespaces",
)


def real_runner(tmp_path, **settings):
    values = {"runner_nix_instantiate": "true", **settings}
    return SubprocessRunner(RunnerConfig(SimpleNamespace(**values)))


@needs_bwrap
def test_a_cell_cannot_see_what_is_outside_its_own_folder(tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("the server's secret")
    result = go(real_runner(tmp_path), f"cat {secret}; ls /home /root /data 2>&1; echo $HOME; pwd")
    assert "the server's secret" not in result.stdout + result.stderr
    assert "No such file" in result.stdout + result.stderr
    home, here = result.stdout.splitlines()[-2:]
    assert home == here and "nixstudio-run-" in here  # its own folder, and it starts there


@needs_bwrap
def test_a_cell_cannot_change_the_system_but_can_write_where_it_should(tmp_path):
    code = (
        "echo ok > mine.txt && cat mine.txt; "
        "touch /usr/x 2>&1 | head -1; touch /usr/bin/x 2>&1 | head -1; "
        "echo scratch > /tmp/scratch && cat /tmp/scratch"
    )
    result = go(real_runner(tmp_path), code)
    lines = result.stdout.splitlines()
    assert lines[0] == "ok" and lines[-1] == "scratch"
    assert sum("Read-only file system" in line or "No such file" in line for line in lines) == 2
    assert not (tmp_path / "scratch").exists()  # /tmp inside is not the server's /tmp
    assert not os.path.exists("/tmp/scratch")


@needs_bwrap
def test_a_cell_is_alone_in_its_own_process_space(tmp_path):
    code = f"echo $$; ls /proc | grep -c '^[0-9]'; kill -0 {os.getpid()} 2>&1 | head -1"
    result = go(real_runner(tmp_path), code)
    own, count, signalled = result.stdout.splitlines()
    assert int(own) < 20 and int(count) < 10  # a handful of processes, not the machine's
    assert "No such process" in signalled  # the server is not there to be signalled


@needs_bwrap
def test_a_cell_cannot_reach_the_network_unless_allowed(tmp_path):
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()
    port = server.getsockname()[1]
    accepted = []

    def accept():
        try:
            connection, _ = server.accept()
            accepted.append(connection)
        except OSError:
            pass

    thread = threading.Thread(target=accept, daemon=True)
    thread.start()
    try:
        code = f"exec 3<>/dev/tcp/127.0.0.1/{port} && echo connected || echo blocked"
        assert go(real_runner(tmp_path), code).stdout.strip() == "blocked"
        assert not accepted
        open_ = go(real_runner(tmp_path, runner_sandbox_network=True), code)
        assert open_.stdout.strip() == "connected"  # the contrast: it is the sandbox that blocks it
        thread.join(2)
        assert accepted
    finally:
        server.close()


@needs_bwrap
def test_the_resource_caps_apply_inside_the_real_sandbox(tmp_path):
    result = go(
        real_runner(tmp_path), "ulimit -v; ulimit -t", max_memory_bytes=512 * MIB, max_cpu_seconds=9
    )
    assert result.stdout.split() == [str(512 * 1024), "9"]
    started = time.monotonic()
    spin = go(real_runner(tmp_path), "while :; do :; done", max_cpu_seconds=1)
    assert (
        not spin.ok and not spin.timed_out and time.monotonic() - started < 8
    )  # the cap, not the clock
    if spin.exit_code in (128 + signal.SIGXCPU, -signal.SIGXCPU):  # how bubblewrap reports a signal
        assert "CPU time" in spin.stderr


def running(marker):
    """Is any process on this machine running a command line that contains ``marker``?"""
    found = []
    for entry in pathlib.Path("/proc").iterdir():
        if entry.name.isdigit():
            try:
                found.append(entry.joinpath("cmdline").read_bytes().replace(b"\0", b" ").decode())
            except OSError:
                continue
    return [line for line in found if marker in line]


@needs_bwrap
def test_a_timeout_takes_the_whole_sandbox_with_it(tmp_path):
    marker = "sleep 77.31"
    code = f"{marker} & {marker}"
    started = time.monotonic()
    result = asyncio.run(
        real_runner(tmp_path).run(RunRequest(code, CellKind.BASH), Limits(0.5, 10_000))
    )
    assert result.timed_out and time.monotonic() - started < 10
    time.sleep(0.3)
    assert not running(marker)  # nothing is left running on the machine


@needs_bwrap
def test_the_environment_is_still_the_clean_one(tmp_path):
    runner = SubprocessRunner(
        RunnerConfig(SimpleNamespace(runner_nix_instantiate="true")),
        environ=lambda: {"PATH": os.environ["PATH"], "DATABASE_URL": "postgres://x"},
    )
    assert go(runner, 'echo "[${DATABASE_URL-unset}]"').stdout == "[unset]\n"
