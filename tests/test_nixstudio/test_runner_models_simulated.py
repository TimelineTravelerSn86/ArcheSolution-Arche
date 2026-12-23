import asyncio
import re
from types import SimpleNamespace

import pytest

from arche.core import protocol_members
from nixstudio.runner import (
    CellKind,
    EvalMode,
    Execution,
    Limits,
    RunnerConfig,
    RunnerSettings,
    RunnerStatus,
    RunRequest,
    SimulatedRunner,
    fake_store_path,
)

LIMITS = Limits(timeout=5.0, max_output_bytes=1000)


def run(runner, request, limits=LIMITS):
    return asyncio.run(runner.run(request, limits))


# -- models ------------------------------------------------------------------------------
def test_an_execution_is_ok_only_with_exit_code_zero_and_no_timeout():
    assert Execution("r", "c", exit_code=0).ok
    assert not Execution("r", "c", exit_code=1).ok
    assert not Execution("r", "c", exit_code=0, timed_out=True).ok
    assert not Execution("r", "c", exit_code=None).ok
    assert Execution("r", "c", "out", exit_code=0).to_dict()["ok"] is True


def test_request_defaults_and_status_dict():
    request = RunRequest("1")
    assert (request.kind, request.mode, request.json_output, request.timeout) == (
        CellKind.NIX,
        EvalMode.EVAL,
        False,
        None,
    )
    assert RunnerStatus("auto", False, False, "n/a", 1, 2, 4, 16).to_dict()["waiting"] == 2


# -- settings ----------------------------------------------------------------------------
def test_defaults_are_conservative():
    config = RunnerConfig(None)
    assert (config.mode, config.timeout, config.max_timeout) == ("auto", 10.0, 60.0)
    assert config.bash_enabled is False  # arbitrary shell is opt-in
    assert config.sandbox == "bubblewrap" and config.sandbox_network is False  # and confined
    assert config.nix_args == "--option restrict-eval true"
    assert (config.concurrency, config.queue_size) == (4, 16)


def test_keys_and_the_protocol_cannot_drift_apart():
    assert {ref.key for ref in RunnerConfig.specs()} == set(protocol_members(RunnerSettings))
    assert all(ref.doc and ref.key.startswith("runner_") for ref in RunnerConfig.specs())


def test_bad_values_are_rejected_by_the_casts():
    for key, bad in [
        ("runner_timeout", 0),
        ("runner_timeout", "x"),
        ("runner_mode", "fast"),
        ("runner_max_code_bytes", 0),
        ("runner_queue_size", -1),
        ("runner_concurrency", 0),
    ]:
        with pytest.raises(ValueError):
            getattr(RunnerConfig(SimpleNamespace(**{key: bad})), key.removeprefix("runner_"))


def test_values_are_read_live_and_coerced():
    source = SimpleNamespace(runner_bash_enabled="yes", runner_timeout="2.5")
    config = RunnerConfig(source)
    assert config.bash_enabled is True and config.timeout == 2.5
    source.runner_timeout = 7
    assert config.timeout == 7.0


# -- simulated runner --------------------------------------------------------------------
def test_prepared_examples_answer_regardless_of_whitespace():
    runner = SimulatedRunner()
    assert run(runner, RunRequest("1  +\n   1")).stdout == "2\n"
    assert run(runner, RunRequest("let x = 2; in x * 21")).stdout == "42\n"
    assert run(runner, RunRequest("builtins.attrNames { a = 1; b = 2; }")).stdout == '[ "a" "b" ]\n'
    result = run(runner, RunRequest("echo hello", CellKind.BASH))
    assert (result.stdout, result.exit_code, result.runner) == ("hello\n", 0, "simulated")


def test_an_unknown_cell_is_refused_honestly_not_faked():
    result = run(SimulatedRunner(), RunRequest("builtins.map (x: x + 1) [ 1 2 ]"))
    assert not result.ok and result.exit_code == 1 and result.stdout == ""
    assert "simulated runner only knows" in result.stderr


def test_instantiate_mode_returns_a_stable_realistic_derivation_path():
    runner = SimulatedRunner()
    first = run(runner, RunRequest('derivation { name = "x"; }', mode=EvalMode.INSTANTIATE))
    again = run(runner, RunRequest('derivation { name = "x"; }', mode=EvalMode.INSTANTIATE))
    other = run(runner, RunRequest("something else", mode=EvalMode.INSTANTIATE))
    assert re.fullmatch(r"/nix/store/[0-9a-df-np-sv-z]{32}-simulated\.drv\n", first.stdout)
    assert first.stdout == again.stdout != other.stdout


def test_fake_store_paths_use_nixs_alphabet_and_length():
    path = fake_store_path("x", name="hello-2.12")
    assert re.fullmatch(r"/nix/store/[0-9a-df-np-sv-z]{32}-hello-2\.12\.drv", path)


def test_custom_scripts_extend_and_override_the_prepared_ones():
    runner = SimulatedRunner(
        {
            (CellKind.NIX, "1 + 1"): ("two\n", "", 0),
            (CellKind.NIX, "boom"): ("", "error: boom\n", 7),
        }
    )
    assert run(runner, RunRequest("1 + 1")).stdout == "two\n"
    failed = run(runner, RunRequest("boom"))
    assert (failed.stderr, failed.exit_code) == ("error: boom\n", 7)


def test_commands_are_labelled_as_simulated_and_never_contain_the_code():
    result = run(SimulatedRunner(), RunRequest("1 + 1"))
    assert "simulated" in result.command and "1 + 1" not in result.command
    assert result.command.startswith("nix-instantiate --eval --strict")


def test_a_delay_is_honoured_and_cut_off_by_the_timeout():
    slow = SimulatedRunner(delay=0.2)
    assert run(slow, RunRequest("1 + 1"), Limits(5, 100)).duration_ms >= 150
    cut = run(slow, RunRequest("1 + 1"), Limits(0.05, 100))
    assert cut.timed_out and cut.exit_code is None and cut.duration_ms < 150


def test_output_is_capped_like_the_real_runner():
    big = SimulatedRunner({(CellKind.BASH, "big"): ("x" * 5000, "", 0)})
    assert len(run(big, RunRequest("big", CellKind.BASH), Limits(5, 100)).stdout) == 100


def test_it_is_always_available_for_every_kind():
    assert SimulatedRunner().available(CellKind.NIX) and SimulatedRunner().available(CellKind.BASH)
