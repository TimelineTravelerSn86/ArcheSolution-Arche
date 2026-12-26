"""nixstudio.scope against a real Nix: the composed programs mean what they should, the line
numbers in Nix's messages come back as cell lines, and a locked nixpkgs really is used.

The last test downloads one commit of nixpkgs from GitHub.
"""

import asyncio
import shutil
import subprocess

import pytest

from arche.engine.presets import standard
from arche.ext.database import DatabaseApi
from arche.settings import EnvSource, SettingsApi
from nixstudio.notebooks import CellDraft, CellType, NotebooksApi, NotebooksProtocol
from nixstudio.runner import RunnerApi
from nixstudio.scope import ScopeApi, ScopeConfig, ScopeService, Source

pytestmark = [
    pytest.mark.real_nix,
    pytest.mark.skipif(shutil.which("nix-instantiate") is None, reason="no nix on the PATH"),
]

#: nixos-26.11 on 2026-12-26
REV = "a70507a5bf7d2cf17e49402ec3da4471a4d2867d"


def evaluate(code, *extra):
    argv = ["nix-instantiate", "--eval", "--strict", *extra, "--expr", code]
    return subprocess.run(argv, capture_output=True, text=True, check=False)


def compose(*codes):
    cells = [Source(n, code) for n, code in enumerate(codes, start=1)]
    return ScopeService(ScopeConfig(None)).compose(cells, len(cells))


def test_definitions_evaluate_as_the_same_let_written_by_hand():
    program = compose("x = 6;\ny = x + 1;  # seven", "f = n: n * y;", "f x")
    by_hand = "let x = 6; y = x + 1; in let f = n: n * y; in f x"
    assert evaluate(program.code).stdout == evaluate(by_hand).stdout != ""


def test_a_definitions_cell_answers_with_its_names():
    program = compose("base = 1;", "b = base;\na = 2;")
    assert evaluate(program.code).stdout == evaluate('[ "a" "b" ]').stdout


@pytest.mark.parametrize(
    "codes, where",
    [
        (("x = 1;", "y = x;\nz = nope;", "z"), "«cell 2»:2:"),
        (("x = 1;", '\n  x + "a"'), "«cell 2»:2:"),
    ],
)
def test_nixs_own_messages_come_back_in_cell_lines(codes, where):
    program = compose(*codes)
    failed = evaluate(program.code)
    assert failed.returncode != 0 and where in program.relabel(failed.stderr)


def test_a_locked_notebook_gets_the_packages_of_that_commit(tmp_path):
    environ = {
        "ARCHE_LOG_CONSOLE": "false",
        "ARCHE_DB_PATH": ":memory:",
        "ARCHE_RUNNER_MODE": "subprocess",
        "ARCHE_RUNNER_NIX_CACHE": str(tmp_path / "cache"),
    }
    engine = standard(settings=SettingsApi(sources=[EnvSource(environ=environ)]))
    engine.use(DatabaseApi()).use(RunnerApi()).use(NotebooksApi()).use(ScopeApi())

    async def main():
        async with engine:
            notebooks = engine.get(NotebooksProtocol)
            cells = [
                CellDraft(CellType.NIX, f"# nixpkgs: {REV}\npkgs = import <nixpkgs> {{ }};"),
                CellDraft(CellType.NIX, "pkgs.hello.version"),
            ]
            made = await notebooks.create("me", cells=cells)
            return await notebooks.run_cell("me", made.id, made.cells[1].id)

    run = asyncio.run(main())
    pin = f"nixpkgs=https://github.com/NixOS/nixpkgs/archive/{REV}.tar.gz"
    nix_says = evaluate("(import <nixpkgs> { }).hello.version", "-I", pin)
    assert (run.execution.exit_code, run.execution.stdout) == (0, nix_says.stdout)
