"""Validation against a real Nix installation.

Everything else in the test-suite runs on built-in samples and a simulated runner, which is
what lets Nix Studio work where Nix is not installed. These tests are the evidence that the
real paths agree with Nix itself. They need ``nix`` on the PATH and are skipped without it;
the CI job ``real-nix`` runs them (``pytest -m real_nix``).

Each test compares Nix Studio with *Nix's own answer* obtained independently from the command
line, never with a number written into the test.
"""

import asyncio
import dataclasses
import json
import os
import shutil
import subprocess

import pytest

from arche.engine import Engine
from arche.pool import PoolApi
from nixstudio.closure import ClosureApi, ClosureProtocol, SourceSpec
from nixstudio.closure.serialization import parse_path_info
from nixstudio.diff import DiffApi, DiffProtocol
from nixstudio.nix import NixApi
from nixstudio.runner import CellKind, EvalMode, RunnerApi, RunnerProtocol, RunRequest

pytestmark = [
    pytest.mark.real_nix,
    pytest.mark.skipif(shutil.which("nix") is None, reason="no nix on the PATH"),
]

NIX = ["nix", "--extra-experimental-features", "nix-command flakes"]


def nix(*args):
    done = subprocess.run([*NIX, *args], capture_output=True, text=True, check=True)
    return done.stdout


def store_path_of_nix():
    """The store path of the nix that is running these tests: a closure that always exists
    locally, needs no network and is big enough to be interesting."""
    real = os.path.realpath(shutil.which("nix"))
    parts = real.split(os.sep)
    if parts[1:3] != ["nix", "store"] or len(parts) < 4:
        pytest.skip(f"nix is not in the Nix store ({real})")
    return os.sep.join(parts[:4])


def raw_entries(raw):
    """``nix path-info --json`` as ``{store path: info}``, whichever of Nix's formats it is."""
    document = json.loads(raw)
    if isinstance(document, dict) and isinstance(document.get("info"), dict):
        store = document.get("storeDir", "/nix/store")
        items = {k if k.startswith("/") else f"{store}/{k}": v for k, v in document["info"].items()}
    elif isinstance(document, dict):
        items = document
    else:
        items = {entry["path"]: entry for entry in document}
    return {path: info for path, info in items.items() if info}


def engine():
    built = Engine(contracts="enforce")
    for extension in (PoolApi(), NixApi(), RunnerApi(), ClosureApi(), DiffApi()):
        built.use(extension)
    return built


def run(coroutine_function):
    async def go():
        async with engine() as running:
            return await coroutine_function(running)

    return asyncio.run(go())


def test_the_runner_evaluates_with_the_real_nix_and_says_so():
    async def check(running):
        runner = running.get(RunnerProtocol)
        return await runner.run(
            RunRequest(code="let x = 2; in x * 21", kind=CellKind.NIX, mode=EvalMode.EVAL)
        )

    execution = run(check)
    assert execution.ok and execution.stdout.strip() == "42"
    assert execution.runner == "subprocess"  # not the simulation


def test_the_closure_analysis_agrees_with_nix_path_info():
    path = store_path_of_nix()
    raw = nix("path-info", "--json", "--recursive", "--closure-size", path)
    expected = raw_entries(raw)
    expected_total = sum(info["narSize"] for info in expected.values())

    async def check(running):
        return await running.get(ClosureProtocol).analyze(SourceSpec(path=path))

    analysis = run(check)
    assert len(analysis) == len(expected)
    assert analysis.total_size == expected_total
    root = expected[path]
    if "closureSize" in root:  # Nix's own total for the root must equal the sum of its closure
        assert root["closureSize"] == expected_total == analysis.total_size


def test_pasted_real_output_is_parsed_exactly_as_nix_printed_it():
    raw = nix("path-info", "--json", "--recursive", store_path_of_nix())
    expected = raw_entries(raw)
    closure = parse_path_info(raw)
    assert len(closure.packages) == len(expected)
    assert sum(p.size for p in closure.packages.values()) == sum(
        i["narSize"] for i in expected.values()
    )
    assert not [w for w in closure.warnings if "not in the data" in w]  # --recursive: complete


def instantiate(marker):
    expression = (
        'derivation { name = "arche-validation"; system = builtins.currentSystem; '
        f'builder = "/bin/sh"; args = [ "-c" "echo > $out" ]; MARKER = "{marker}"; }}'
    )
    done = subprocess.run(
        ["nix-instantiate", "--expr", expression], capture_output=True, text=True, check=True
    )
    return done.stdout.strip()


def test_the_diff_of_two_real_derivations_names_what_differs():
    one, two = instantiate("first-value"), instantiate("second-value")
    assert one != two

    async def check(running):
        return await running.get(DiffProtocol).derivations(
            SourceSpec(path=one), SourceSpec(path=two), recursive=False
        )

    result = run(check)
    text = json.dumps(dataclasses.asdict(result), default=str)
    assert "MARKER" in text and "first-value" in text and "second-value" in text
