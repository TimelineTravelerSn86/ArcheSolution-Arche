"""nixstudio.scope: definitions across cells, the nixpkgs lock, and messages in cell terms."""

import asyncio
import os
import stat
from pathlib import Path

import pytest

from arche.audit import audit_source
from arche.core import conformance
from arche.engine import Engine
from arche.engine.presets import standard
from arche.ext.database import DatabaseApi
from arche.settings import EnvSource, SettingsApi
from nixstudio.api.errors import http_error_for
from nixstudio.notebooks import CellDraft, CellType, NotebooksApi, NotebooksProtocol
from nixstudio.runner import Execution, Limits, RunnerApi, RunnerProtocol, RunRequest
from nixstudio.scope import LockError, ScopeApi, ScopeConfig, ScopeProtocol, ScopeService, Source
from nixstudio.workspace import WorkspaceApi
from nixstudio.workspace.service import CellRunner

REV = "a" * 40
LOCK = f"# nixpkgs: {REV}\n"
URL = f"https://github.com/NixOS/nixpkgs/archive/{REV}.tar.gz"


def compose(*codes, target=None, **settings):
    service = ScopeService(ScopeConfig(None))
    cells = [Source(n, code) for n, code in enumerate(codes, start=1)]
    return service.compose(cells, target or len(cells))


# -- definitions ------------------------------------------------------------------------
def test_a_cell_with_nothing_above_it_is_left_exactly_as_written():
    program = compose("1 + 1  # done")
    assert (program.code, program.segments, program.nixpkgs) == ("1 + 1  # done", (), "")


def test_the_definitions_above_are_in_scope_and_the_nearest_is_innermost():
    program = compose("x = 1;", "x = 2;  # again", "x")
    assert program.code == "let\nx = 1;\nin\nlet\nx = 2;  # again\nin\nx"


def test_cells_below_and_expression_cells_add_nothing():
    program = compose("1 + 1", "y = 2;", "z = 3;", target=2)
    assert program.code == "builtins.attrNames (rec {\ny = 2;\n})" and program.defines


@pytest.mark.parametrize(
    "code",
    [
        "x = 1;",
        "# about\n/* x == y */\n  a.b = 1;",
        "inherit (pkgs) hello;",
        "x # why\n = 1;",
        "",
        "# only a note",
    ],
)
def test_what_counts_as_definitions(code):
    assert compose(code).defines


@pytest.mark.parametrize(
    "code",
    [
        "a == b",
        "x: x",
        "{ a ? 1 }: a",
        "let x = 1; in x",
        "rec { a = 1; }",
        "inheritance",
        '"a = 1;"',
        "#" * 5_000 + "\nhello",  # must not backtrack for ever
    ],
)
def test_what_is_an_expression(code):
    assert not compose(code).defines


# -- the lock ---------------------------------------------------------------------------
def test_a_lock_in_any_cell_pins_the_whole_notebook():
    assert compose("1", LOCK + "x = 1;", target=1).nixpkgs == URL


def test_the_same_commit_may_be_named_twice():
    assert compose(LOCK + "1", LOCK + "2").nixpkgs == URL


def test_a_lock_is_read_only_from_the_comments_that_open_a_cell():
    assert compose("''\n# nixpkgs: main\n''").nixpkgs == ""


@pytest.mark.parametrize("value", ["nixos-26.05", "A" * 40, "abc123"])
def test_anything_but_a_commit_is_refused_and_says_how_to_find_one(value):
    with pytest.raises(LockError, match="git ls-remote"):
        compose(f"# nixpkgs: {value}\n1")


def test_two_commits_in_one_notebook_are_refused_naming_both_cells():
    with pytest.raises(LockError, match="cells 1 and 2"):
        compose(LOCK + "1", f"# nixpkgs: {'b' * 40}\n2")


def test_a_bad_lock_is_the_callers_mistake():
    assert http_error_for(LockError("no"))[0] == 422


def test_it_can_be_switched_off():
    settings = SettingsApi(sources=[EnvSource(environ={"ARCHE_SCOPE_ENABLED": "false"})])
    engine = standard(settings=settings).use(ScopeApi())
    engine.wire()
    scope = engine.get(ScopeProtocol)
    program = scope.compose([Source(1, "x = 1;"), Source(2, LOCK + "x")], 2)
    assert (program.code, program.nixpkgs) == (LOCK + "x", "")


# -- messages ---------------------------------------------------------------------------
# the layout Nix 2.18 prints; tests/real_nix checks it against whichever Nix is installed
NIX_SAYS = """error: undefined variable 'nope'

       at «string»:6:5:

            5| y = x;
            6| z = nope;
             |     ^
            7| in"""


def test_positions_are_given_in_the_cells_own_lines():
    program = compose("x = 1;", "y = x;\nz = nope;", "z")
    assert program.relabel(NIX_SAYS) == (
        "error: undefined variable 'nope'\n\n       at «cell 2»:2:5:\n\n"
        "            1| y = x;\n            2| z = nope;\n             |     ^"
    )


def test_messages_about_other_files_are_not_touched():
    other = "       at /nix/store/abc/default.nix:6:5:\n\n            6| z"
    assert compose("x = 1;", "x").relabel(other) == other


# -- notebooks --------------------------------------------------------------------------
class Recording:
    """A runner that keeps what it was asked and complains about line 4 of it."""

    def __init__(self):
        self.requests = []

    async def run(self, request):
        self.requests.append(request)
        return Execution("fake", "fake", "", "error: x\n at «string»:4:1:\n", 1)


def notebook_scenario(body):
    environ = {"ARCHE_LOG_CONSOLE": "false", "ARCHE_DB_PATH": ":memory:"}
    engine = standard(settings=SettingsApi(sources=[EnvSource(environ=environ)]))
    engine.use(DatabaseApi()).use(RunnerApi()).use(NotebooksApi()).use(ScopeApi())

    async def main():
        async with engine:
            notebooks, runner = engine.get(NotebooksProtocol), Recording()
            notebooks.use_runner(runner)
            cells = [
                CellDraft(CellType.MARKDOWN, "# title"),
                CellDraft(CellType.NIX, "x = 1;"),
                CellDraft(CellType.NIX, "x + 1"),
            ]
            made = await notebooks.create("me", cells=cells)
            return await body(notebooks, runner, made)

    return asyncio.run(main())


def test_running_a_cell_sends_its_program_and_answers_in_cell_lines():
    async def body(notebooks, runner, made):
        run = await notebooks.run_cell("me", made.id, made.cells[2].id)
        assert runner.requests[0].code == "let\nx = 1;\nin\nx + 1"
        assert "«cell 3»:1:1" in run.execution.stderr  # numbered as the notebook shows them
        assert run.stored and run.cell.outputs[0].text == run.execution.stderr

    notebook_scenario(body)


def test_a_streamed_run_reports_messages_once_already_in_cell_lines():
    async def body(notebooks, runner, made):
        events = [e async for e in notebooks.stream_cell("me", made.id, made.cells[2].id)]
        errors = [e.text for e in events if getattr(e, "stream", "") == "stderr"]
        assert errors == ["error: x\n at «cell 3»:1:1:\n"]

    notebook_scenario(body)


def test_a_bad_lock_is_refused_before_anything_runs():
    async def body(notebooks, runner, made):
        await notebooks.add_cell("me", made.id, CellDraft(CellType.NIX, "# nixpkgs: main\n1"))
        with pytest.raises(LockError):
            await anext(notebooks.stream_cell("me", made.id, made.cells[2].id))
        assert runner.requests == []

    notebook_scenario(body)


# -- fetching the locked nixpkgs ----------------------------------------------------------
class Adapter:
    name = "subprocess"

    def __init__(self, fetch_code=0):
        self.fetch_code, self.seen = fetch_code, []

    def available(self, kind):
        return True

    async def run(self, request, limits: Limits):
        self.seen.append((request.code, request.nixpkgs, limits.timeout))
        self.file_caps = [*getattr(self, "file_caps", []), limits.max_file_bytes]
        code = self.fetch_code if request.code == "<nixpkgs>" else 0
        return Execution(self.name, "cmd", "ok", "boom" if code else "", code)


def run_locked(adapter, request):
    settings = SettingsApi(sources=[EnvSource(environ={"ARCHE_RUNNER_MODE": "subprocess"})])
    engine = standard(settings=settings).use(
        RunnerApi(adapters={"subprocess": adapter, "simulated": Adapter()})
    )

    async def main():
        async with engine:
            return await engine.get(RunnerProtocol).run(request)

    return asyncio.run(main())


def test_the_download_has_its_own_budget_and_the_cell_keeps_the_usual_one():
    adapter = Adapter()
    assert run_locked(adapter, RunRequest("hello", nixpkgs=URL)).ok
    assert adapter.seen == [("<nixpkgs>", URL, 300.0), ("hello", URL, 10.0)]
    assert adapter.file_caps == [0, 64 * 1024 * 1024]  # uncapped download, capped cell


def test_a_failed_download_is_reported_and_the_cell_does_not_run():
    adapter = Adapter(fetch_code=1)
    result = run_locked(adapter, RunRequest("hello", nixpkgs=URL))
    assert result.stderr == "error: could not fetch the locked nixpkgs\nboom"
    assert result.stdout == "" and len(adapter.seen) == 1


def test_an_unlocked_cell_fetches_nothing():
    adapter = Adapter()
    run_locked(adapter, RunRequest("hello"))
    assert [code for code, _, _ in adapter.seen] == ["hello"]


@pytest.mark.skipif(os.name != "posix", reason="needs a shell script")
def test_a_locked_run_passes_the_pin_and_keeps_nixs_cache(tmp_path):
    fake = tmp_path / "nix-instantiate"
    fake.write_text('#!/bin/sh\necho "$XDG_CACHE_HOME"\necho "$@"\n')
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    environ = {
        "ARCHE_RUNNER_MODE": "subprocess",
        "ARCHE_RUNNER_NIX_INSTANTIATE": str(fake),
        "ARCHE_RUNNER_NIX_CACHE": str(tmp_path / "cache"),
    }
    engine = standard(settings=SettingsApi(sources=[EnvSource(environ=environ)])).use(RunnerApi())

    async def main():
        async with engine:
            return await engine.get(RunnerProtocol).run(RunRequest("1", nixpkgs=URL))

    result = asyncio.run(main())
    cache, arguments = result.stdout.splitlines()[:2]
    assert Path(cache) == tmp_path / "cache" and Path(cache).is_dir()
    assert f"-I nixpkgs={URL}" in arguments and f"-I nixpkgs={URL}" in result.command


def test_a_sandbox_is_not_stopped_between_the_download_and_the_cell():
    class Sandbox:
        stops = 0

        async def start(self, owner, box):
            pass

        async def stop(self, owner, box):
            self.stops += 1

        def exec_argv(self, owner, box, *flags):
            return ["false"]

    sandbox = Sandbox()
    service = WorkspaceApi(sandbox=sandbox).service

    async def main():
        async with CellRunner(service, "me").held():
            await service.enter("me", "main")
            await service.leave("me", "main")
            assert sandbox.stops == 0
        assert sandbox.stops == 1

    asyncio.run(main())


# -- the module -------------------------------------------------------------------------
def test_the_module_honours_its_contract_reports_health_and_has_the_anatomy():
    async def main():
        async with Engine(contracts="enforce").use(ScopeApi()) as engine:
            assert conformance(ScopeProtocol, engine.get(ScopeProtocol)) == ()
            return await engine.health()

    assert asyncio.run(main()).ok
    import nixstudio.scope as module

    assert audit_source(Path(module.__file__).parent).passes(strict=True)
