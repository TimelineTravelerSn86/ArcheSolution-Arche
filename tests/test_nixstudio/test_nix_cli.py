"""Running the nix tool: a stand-in executable, so every behaviour is exercised for real."""

import asyncio
import os
import shutil
import stat
import time
from types import SimpleNamespace

import pytest

from nixstudio.nix import (
    NixCli,
    NixCommandError,
    NixConfig,
    NixOutputTooLargeError,
    NixTargetNotAllowedError,
    NixTimeoutError,
    NixUnavailableError,
)

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="bash is not installed")
HASH = "mfi6v7rpzm8s0ikbab2r6pdh04qnsxsb"


def aio(test):
    def wrapper(tmp_path):
        return asyncio.run(test(tmp_path))

    wrapper.__name__, wrapper.__doc__ = test.__name__, test.__doc__
    return wrapper


SCRIPT = """#!/usr/bin/env bash
printf '%s\\n' "$@" > "{log}"
case "$*" in
  *--version*) echo "nix (Nix) 2.24.9" ;;
  *fail*) echo "warning: noise" >&2; echo "error: path is not valid" >&2; exit 3 ;;
  *slow*) sleep 30 ;;
  *big*) head -c 3000000 /dev/zero | tr '\\0' 'x' ;;
  *env*) env ;;
  *straggler*) (sleep 30 &); echo finished ;;
  *spawn*) sleep 30 & echo $! > "{pidfile}"; wait ;;
  *noisy*) head -c 100000 /dev/zero | tr '\\0' 'e' >&2; echo out ;;
  *) echo "answer for: $*" ;;
esac
"""


def make(tmp_path, **settings):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log, pidfile = tmp_path / "args.log", tmp_path / "pid"
    script = bin_dir / "nix"
    script.write_text(SCRIPT.format(log=log, pidfile=pidfile))
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    environ = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "SECRET_TOKEN": "hunter2",
        "NIX_PATH": "x=y",
    }
    config = NixConfig(SimpleNamespace(**settings) if settings else None)
    return NixCli(config, environ=environ), log, pidfile


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


# -- running ------------------------------------------------------------------------------
@aio
async def test_the_answer_comes_back_as_text(tmp_path):
    cli, _, _ = make(tmp_path)
    expected = "answer for: --extra-experimental-features nix-command path-info --json x\n"
    assert await cli.run(["path-info", "--json", "x"]) == expected


@aio
async def test_the_extra_arguments_come_first_and_each_argument_stays_whole(tmp_path):
    cli, log, _ = make(tmp_path, nix_args="--option 'a b' c")
    await cli.run(["path-info", "; rm -rf /", "$(touch pwned)", "two words"])
    assert log.read_text().splitlines() == [
        "--option",
        "a b",
        "c",
        "path-info",
        "; rm -rf /",
        "$(touch pwned)",
        "two words",
    ]
    assert not (tmp_path / "pwned").exists()  # nothing was interpreted by a shell


@aio
async def test_a_failure_carries_nix_s_own_last_line_and_its_exit_code(tmp_path):
    cli, _, _ = make(tmp_path)
    with pytest.raises(NixCommandError) as caught:
        await cli.run(["fail"])
    assert str(caught.value) == "error: path is not valid"
    assert caught.value.code == 3 and "warning: noise" in caught.value.stderr


@aio
async def test_the_environment_holds_no_secrets_but_keeps_nix_settings(tmp_path):
    cli, _, _ = make(tmp_path)
    text = await cli.run(["env"])
    assert "SECRET_TOKEN" not in text and "hunter2" not in text
    assert "NIX_PATH=x=y" in text


@aio
async def test_it_runs_in_a_private_empty_directory_that_is_removed_afterwards(tmp_path):
    cli, _, _ = make(tmp_path)
    text = await cli.run(["env"])
    home = next(line for line in text.splitlines() if line.startswith("HOME="))[5:]
    assert "nixstudio-nix-" in home and not os.path.exists(home)


# -- limits -------------------------------------------------------------------------------
@aio
async def test_a_call_that_takes_too_long_is_killed(tmp_path):
    cli, _, _ = make(tmp_path)
    started = time.monotonic()
    with pytest.raises(NixTimeoutError, match="0.3 seconds"):
        await cli.run(["slow"], timeout=0.3)
    assert time.monotonic() - started < 4


@aio
async def test_the_timeout_comes_from_the_settings_unless_given(tmp_path):
    cli, _, _ = make(tmp_path, nix_timeout=0.3)
    with pytest.raises(NixTimeoutError):
        await cli.run(["slow"])


@aio
async def test_a_timeout_kills_everything_the_call_started(tmp_path):
    cli, _, pidfile = make(tmp_path)
    with pytest.raises(NixTimeoutError):
        await cli.run(["spawn"], timeout=0.5)
    pid = int(pidfile.read_text())
    deadline = time.monotonic() + 3
    while alive(pid) and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    assert not alive(pid)


@aio
async def test_too_much_output_kills_the_call_and_says_so(tmp_path):
    cli, _, _ = make(tmp_path, nix_max_output_bytes=100_000)
    with pytest.raises(NixOutputTooLargeError, match="100000"):
        await cli.run(["big"])


@aio
async def test_output_within_the_limit_is_returned_whole(tmp_path):
    cli, _, _ = make(tmp_path, nix_max_output_bytes=4_000_000)
    assert len(await cli.run(["big"])) == 3_000_000


@aio
async def test_noise_on_stderr_is_capped_and_does_not_hurt_a_successful_call(tmp_path):
    cli, _, _ = make(tmp_path)
    assert await cli.run(["noisy"]) == "out\n"


@aio
async def test_a_child_left_holding_the_pipe_does_not_make_a_finished_call_time_out(tmp_path):
    cli, _, _ = make(tmp_path)
    started = time.monotonic()
    assert await cli.run(["straggler"], timeout=10) == "finished\n"
    assert time.monotonic() - started < 6


@aio
async def test_cancelling_a_call_kills_the_process(tmp_path):
    cli, _, pidfile = make(tmp_path)
    task = asyncio.ensure_future(cli.run(["spawn"], timeout=30))
    deadline = time.monotonic() + 5
    while not pidfile.exists() and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    pid = int(pidfile.read_text())
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    deadline = time.monotonic() + 3
    while alive(pid) and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    assert not alive(pid)


# -- not installed, bad settings ----------------------------------------------------------
@aio
async def test_a_missing_nix_is_an_unavailable_error_not_a_crash(tmp_path):
    cli = NixCli(
        NixConfig(SimpleNamespace(nix_command="no-such-nix-anywhere")),
        environ={"PATH": "/nonexistent"},
    )
    assert not cli.available
    with pytest.raises(NixUnavailableError, match="no-such-nix-anywhere"):
        await cli.run(["--version"])
    await cli.probe()  # best effort: nothing raised
    assert cli.version is None


@aio
async def test_arguments_that_cannot_be_split_are_refused_clearly(tmp_path):
    cli, _, _ = make(tmp_path, nix_args="--option 'unterminated")
    with pytest.raises(NixUnavailableError, match="nix_args"):
        await cli.run(["x"])


@aio
async def test_the_version_is_learned_at_start_and_reported_by_health(tmp_path):
    cli, _, _ = make(tmp_path)
    assert cli.version is None
    await cli.probe()
    assert cli.version == "2.24.9"
    health = cli.health()
    assert health.status.value == "ok" and dict(health.data) == {
        "available": True,
        "version": "2.24.9",
    }


@aio
async def test_health_without_nix_is_ok_but_says_it_is_not_there(tmp_path):
    cli = NixCli(NixConfig(SimpleNamespace(nix_command="nope")), environ={"PATH": "/nonexistent"})
    health = cli.health()
    assert (
        health.status.value == "ok"
        and health.data["available"] is False
        and "not installed" in health.data["note"]
    )


# -- what may be asked about --------------------------------------------------------------
def policy(**settings):
    return NixCli(NixConfig(SimpleNamespace(**settings) if settings else None), environ={})


def test_a_store_path_or_a_file_inside_one_is_passed_as_the_store_path():
    cli = policy()
    assert (
        cli.resolve_target(f"/nix/store/{HASH}-hello-2.12.1") == f"/nix/store/{HASH}-hello-2.12.1"
    )
    assert (
        cli.resolve_target(f"  /nix/store/{HASH}-hello-2.12.1/bin/hello \n")
        == f"/nix/store/{HASH}-hello-2.12.1"
    )


@pytest.mark.parametrize("bad", ["", "   ", "-v", "--option", "a\nb", "a\x00b", "-"])
def test_anything_that_could_be_read_as_an_option_or_is_malformed_is_refused(bad):
    with pytest.raises(NixTargetNotAllowedError):
        policy(nix_allow_installables=True).resolve_target(bad)


def test_a_symlink_into_the_store_is_followed_and_one_out_of_it_is_refused(monkeypatch):
    target = f"/nix/store/{HASH}-nixos-system-host-24.05"
    links = {"/run/current-system": target, "/home/me/result": "/home/me/elsewhere"}
    monkeypatch.setattr(os.path, "realpath", lambda p: links.get(p, p))
    cli = policy()
    assert cli.resolve_target("/run/current-system") == target
    with pytest.raises(NixTargetNotAllowedError, match="does not point into the Nix store"):
        cli.resolve_target("/home/me/result")


def test_following_symlinks_can_be_switched_off(monkeypatch):
    monkeypatch.setattr(os.path, "realpath", lambda p: f"/nix/store/{HASH}-x")
    cli = policy(nix_resolve_symlinks=False)
    # a direct store path is still fine
    assert cli.resolve_target(f"/nix/store/{HASH}-x") == f"/nix/store/{HASH}-x"
    with pytest.raises(NixTargetNotAllowedError, match="only store paths"):
        cli.resolve_target("/run/current-system")


def test_installables_are_refused_unless_enabled():
    with pytest.raises(NixTargetNotAllowedError, match="nix_allow_installables"):
        policy().resolve_target("nixpkgs#hello")
    with pytest.raises(NixTargetNotAllowedError):
        # relative: neither a store path nor an absolute symlink
        policy().resolve_target("./result")
    enabled = policy(nix_allow_installables=True)
    assert enabled.allows_installables and not policy().allows_installables
    assert enabled.resolve_target("nixpkgs#hello") == "nixpkgs#hello"
