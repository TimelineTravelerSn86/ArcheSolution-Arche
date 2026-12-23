"""The notebooks service on the real stack: settings, logging, pool, database and runner."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from arche.engine.presets import standard
from arche.ext.database import DatabaseApi
from arche.settings import EnvSource, SettingsApi
from nixstudio.notebooks import (
    CellDraft,
    CellNotFoundError,
    CellPatch,
    CellType,
    ImportFormatError,
    Insertion,
    InvalidNotebookError,
    LimitExceededError,
    NotebookNotFoundError,
    NotebooksApi,
    NotebooksProtocol,
    NotebooksUnavailableError,
    RevisionConflictError,
    UnknownFormatError,
)
from nixstudio.runner import EvalMode, Execution, RunnerApi, RunnerBusyError

OWNER = "demo"


def scenario(env=None):
    """Run an async test body against a started engine; the body gets ``(service, ctx)``."""

    def decorate(body):
        def test():
            environ = {
                "ARCHE_LOG_CONSOLE": "false",
                "ARCHE_DB_PATH": ":memory:",
                "ARCHE_RUNNER_MODE": "simulated",
                **(env or {}),
            }
            settings_api = SettingsApi(sources=[EnvSource(environ=environ)])
            engine = standard(settings=settings_api)
            engine.use(DatabaseApi()).use(RunnerApi()).use(NotebooksApi())

            async def main():
                async with engine:
                    ctx = SimpleNamespace(engine=engine, settings=settings_api.settings)
                    return await body(engine.get(NotebooksProtocol), ctx)

            return asyncio.run(main())

        test.__name__, test.__doc__ = body.__name__, body.__doc__
        return test

    return decorate


def nix(source="1 + 1", **kw):
    return CellDraft(CellType.NIX, source, **kw)


def md(source="# note"):
    return CellDraft(CellType.MARKDOWN, source)


def ids(notebook):
    return [c.id for c in notebook.cells]


def sources(notebook):
    return [c.source for c in notebook.cells]


class FakeRunner:
    def __init__(self, execution=None, error=None, during=None):
        self.execution = execution or Execution("fake", "fake-cmd", "out\n", "", 0, 5.0)
        self.error, self.during, self.requests = error, during, []

    async def run(self, request):
        self.requests.append(request)
        if self.during:
            await self.during()
        if self.error:
            raise self.error
        return self.execution


# -- creating and reading -----------------------------------------------------------------
@scenario()
async def test_a_new_notebook_gets_defaults_an_id_and_revision_one(svc, ctx):
    notebook = await svc.create(OWNER)
    assert (notebook.title, notebook.cells, notebook.tags, notebook.revision) == (
        "Untitled",
        (),
        (),
        1,
    )
    assert notebook.owner == OWNER and len(notebook.id) == 16
    assert notebook.created_at == notebook.updated_at
    assert await svc.get(OWNER, notebook.id) == notebook


@scenario()
async def test_titles_tags_and_cells_are_normalised_on_the_way_in(svc, ctx):
    notebook = await svc.create(
        OWNER,
        title="  Learning   let ",
        tags=["Nix Flakes", "basics", "nix  flakes"],
        cells=[md("# Hi\r\nthere"), nix("let x = 1;\r\nin x")],
    )
    assert notebook.title == "Learning let" and notebook.tags == ("basics", "nix-flakes")
    assert sources(notebook) == ["# Hi\nthere", "let x = 1;\nin x"]
    assert len(set(ids(notebook))) == 2


@scenario()
async def test_a_notebook_belongs_to_its_owner_alone(svc, ctx):
    mine = await svc.create("alice", title="mine")
    for action in (
        svc.get("bob", mine.id),
        svc.update("bob", mine.id, title="x"),
        svc.delete("bob", mine.id),
        svc.duplicate("bob", mine.id),
        svc.add_cell("bob", mine.id, nix()),
        svc.export("bob", mine.id),
        svc.run_cell("bob", mine.id, "c"),
    ):
        with pytest.raises(NotebookNotFoundError):
            await action
    assert (await svc.list("bob")).total == 0 and await svc.tags("bob") == ()
    assert (await svc.get("alice", mine.id)).title == "mine"


@scenario()
async def test_an_unknown_notebook_is_not_found(svc, ctx):
    with pytest.raises(NotebookNotFoundError, match="no notebook 'nope'"):
        await svc.get(OWNER, "nope")


# -- validation and limits ----------------------------------------------------------------
@scenario()
async def test_invalid_input_creates_nothing(svc, ctx):
    bad = [
        {"title": "  "},
        {"cells": [CellDraft("python", "x")]},
        {"cells": [nix(mode="turbo")]},
        {"cells": [nix("a\x00b")]},
        {"cells": [CellDraft(CellType.NIX, "1", metadata={"x": {1, 2}})]},
        {"tags": [""]},
    ]
    for arguments in bad:
        with pytest.raises(InvalidNotebookError):
            await svc.create(OWNER, **arguments)
    assert (await svc.list(OWNER)).total == 0


@scenario({"ARCHE_NOTEBOOKS_MAX_NOTEBOOKS": "2"})
async def test_the_number_of_notebooks_per_owner_is_limited(svc, ctx):
    first = await svc.create(OWNER, title="1")
    await svc.create(OWNER, title="2")
    with pytest.raises(LimitExceededError, match="2 notebooks"):
        await svc.create(OWNER, title="3")
    with pytest.raises(LimitExceededError):
        await svc.duplicate(OWNER, first.id)
    with pytest.raises(LimitExceededError):
        await svc.import_notebook(OWNER, "1 + 1")
    await svc.create("someone-else")  # the limit is per owner
    await svc.delete(OWNER, first.id)
    await svc.create(OWNER, title="3")  # room again


@scenario(
    {
        "ARCHE_NOTEBOOKS_MAX_CELLS": "2",
        "ARCHE_NOTEBOOKS_MAX_CELL_BYTES": "8",
        "ARCHE_NOTEBOOKS_MAX_NOTEBOOK_BYTES": "12",
    }
)
async def test_cell_count_and_sizes_are_limited(svc, ctx):
    with pytest.raises(LimitExceededError, match="3 cells"):
        await svc.create(OWNER, cells=[nix(), nix(), nix()])
    with pytest.raises(LimitExceededError, match="9 bytes"):
        await svc.create(OWNER, cells=[nix("123456789")])
    with pytest.raises(LimitExceededError, match="notebook would be 14 bytes"):
        await svc.create(OWNER, cells=[nix("1234567"), nix("1234567")])
    notebook = await svc.create(OWNER, cells=[nix("1234567")])
    with pytest.raises(LimitExceededError, match="notebook would be 14 bytes"):
        await svc.add_cell(OWNER, notebook.id, nix("1234567"))
    await svc.add_cell(OWNER, notebook.id, nix("12345"))
    with pytest.raises(LimitExceededError, match="3 cells"):
        await svc.add_cell(OWNER, notebook.id, nix("1"))
    with pytest.raises(LimitExceededError):
        await svc.update_cell(
            OWNER, notebook.id, notebook.cells[0].id, CellPatch(source="12345678")
        )
    changed = await svc.update_cell(OWNER, notebook.id, notebook.cells[0].id, CellPatch(source="1"))
    assert changed.cell.source == "1"  # shrinking is always fine


@scenario()
async def test_limits_are_read_live_from_settings(svc, ctx):
    notebook = await svc.create(OWNER, cells=[nix(), nix()])
    ctx.settings.set("notebooks_max_cells", 2)
    with pytest.raises(LimitExceededError):
        await svc.add_cell(OWNER, notebook.id, nix())
    ctx.settings.set("notebooks_max_cells", 3)
    await svc.add_cell(OWNER, notebook.id, nix())


# -- listing ------------------------------------------------------------------------------
@scenario({"ARCHE_NOTEBOOKS_MAX_PAGE_SIZE": "3"})
async def test_listing_pages_filters_and_clamps(svc, ctx):
    for index in range(5):
        await svc.create(OWNER, title=f"nb {index}", tags=["even" if index % 2 == 0 else "odd"])
    page = await svc.list(OWNER)
    assert (page.total, page.limit, page.offset, len(page.items)) == (5, 3, 0, 3)
    rest = await svc.list(OWNER, offset=3)
    assert len(rest.items) == 2 and not ({s.id for s in page.items} & {s.id for s in rest.items})
    assert (await svc.list(OWNER, limit=500)).limit == 3
    assert (await svc.list(OWNER, tag="EVEN")).total == 3
    assert (await svc.list(OWNER, query="nb 4")).total == 1


@scenario()
async def test_listing_refuses_bad_arguments(svc, ctx):
    for arguments in ({"order": "random"}, {"limit": 0}, {"offset": -1}):
        with pytest.raises(InvalidNotebookError):
            await svc.list(OWNER, **arguments)
    assert [s.title for s in (await svc.list(OWNER, order="title")).items] == []


# -- updating -----------------------------------------------------------------------------
@scenario()
async def test_changing_the_title_tags_or_metadata_raises_the_revision_once(svc, ctx):
    notebook = await svc.create(OWNER, title="old")
    summary = await svc.update(OWNER, notebook.id, title="new", tags=["a"], metadata={"k": 1})
    assert (summary.title, summary.tags, summary.revision) == ("new", ("a",), 2)
    again = await svc.get(OWNER, notebook.id)
    assert again.metadata == {"k": 1} and again.updated_at >= notebook.updated_at


@scenario()
async def test_an_update_that_changes_nothing_does_not_raise_the_revision(svc, ctx):
    notebook = await svc.create(OWNER, title="same", tags=["a"])
    summary = await svc.update(OWNER, notebook.id, title="same", tags=["A"])
    assert (
        summary.revision == 1
        and (await svc.get(OWNER, notebook.id)).updated_at == notebook.updated_at
    )


@scenario()
async def test_a_stale_revision_is_refused_and_changes_nothing(svc, ctx):
    notebook = await svc.create(OWNER, title="v1")
    await svc.update(OWNER, notebook.id, title="v2")
    with pytest.raises(RevisionConflictError) as caught:
        await svc.update(OWNER, notebook.id, title="mine", expected_revision=1)
    assert (caught.value.expected, caught.value.actual) == (1, 2)
    assert (await svc.get(OWNER, notebook.id)).title == "v2"
    ok = await svc.update(OWNER, notebook.id, title="v3", expected_revision=2)
    assert ok.revision == 3


@scenario()
async def test_a_bad_update_changes_nothing(svc, ctx):
    notebook = await svc.create(OWNER, title="keep", tags=["a"])
    with pytest.raises(InvalidNotebookError):
        await svc.update(OWNER, notebook.id, title="")
    with pytest.raises(InvalidNotebookError):
        await svc.update(OWNER, notebook.id, metadata=[1])
    after = await svc.get(OWNER, notebook.id)
    assert (after.title, after.tags, after.revision) == ("keep", ("a",), 1)


@scenario()
async def test_deleting_removes_the_notebook_and_everything_in_it(svc, ctx):
    notebook = await svc.create(OWNER, tags=["t"], cells=[nix(), nix()])
    await svc.delete(OWNER, notebook.id)
    with pytest.raises(NotebookNotFoundError):
        await svc.get(OWNER, notebook.id)
    with pytest.raises(NotebookNotFoundError):
        await svc.delete(OWNER, notebook.id)
    assert ctx.engine.get(NotebooksProtocol).stats().cells == 0 and await svc.tags(OWNER) == ()


# -- duplicating --------------------------------------------------------------------------
@scenario()
async def test_a_copy_has_its_own_identity_but_the_same_content_and_outputs(svc, ctx):
    original = await svc.create(OWNER, title="Original", tags=["t"], cells=[md(), nix("1 + 1")])
    await svc.run_cell(OWNER, original.id, original.cells[1].id)
    original = await svc.get(OWNER, original.id)
    copy = await svc.duplicate(OWNER, original.id)
    assert copy.id != original.id and copy.title == "Original (copy)" and copy.revision == 1
    assert (copy.tags, ids(copy), sources(copy)) == (
        original.tags,
        ids(original),
        sources(original),
    )
    assert copy.cells[1].outputs == original.cells[1].outputs != ()
    await svc.update_cell(OWNER, copy.id, copy.cells[1].id, CellPatch(source="2 + 2"))
    assert sources(await svc.get(OWNER, original.id)) == sources(original)  # independent


@scenario({"ARCHE_NOTEBOOKS_MAX_TITLE_LENGTH": "12"})
async def test_a_copy_title_always_fits_the_title_limit(svc, ctx):
    notebook = await svc.create(OWNER, title="123456789012")
    assert (await svc.duplicate(OWNER, notebook.id)).title == "12345 (copy)"
    assert (await svc.duplicate(OWNER, notebook.id, title="mine")).title == "mine"


# -- cells --------------------------------------------------------------------------------
@scenario()
async def test_cells_are_added_at_the_end_or_at_an_index(svc, ctx):
    notebook = await svc.create(OWNER, cells=[nix("a"), nix("c")])
    end = await svc.add_cell(OWNER, notebook.id, nix("d"))
    middle = await svc.add_cell(OWNER, notebook.id, nix("b"), index=1)
    front = await svc.add_cell(OWNER, notebook.id, nix("0"), index=0)
    assert (end.revision, middle.revision, front.revision) == (2, 3, 4)
    assert sources(await svc.get(OWNER, notebook.id)) == ["0", "a", "b", "c", "d"]


@scenario()
async def test_an_index_outside_the_notebook_is_refused(svc, ctx):
    notebook = await svc.create(OWNER, cells=[nix()])
    for index in (-1, 2):
        with pytest.raises(InvalidNotebookError, match="between 0 and 1"):
            await svc.add_cell(OWNER, notebook.id, nix(), index=index)
    with pytest.raises(InvalidNotebookError, match="between 0 and 0"):
        await svc.move_cell(OWNER, notebook.id, notebook.cells[0].id, 1)
    assert (await svc.get(OWNER, notebook.id)).revision == 1


@scenario()
async def test_the_change_describes_the_new_cell_and_revision(svc, ctx):
    notebook = await svc.create(OWNER)
    change = await svc.add_cell(
        OWNER, notebook.id, nix("1", mode=EvalMode.INSTANTIATE, json_output=True)
    )
    assert (
        change.cell.source == "1"
        and change.cell.mode is EvalMode.INSTANTIATE
        and change.cell.json_output
    )
    assert change.revision == 2 and change.updated_at >= notebook.updated_at


# -- adding several cells at once ---------------------------------------------------------
@scenario()
async def test_several_cells_are_added_in_one_step_at_the_end_or_at_an_index(svc, ctx):
    notebook = await svc.create(OWNER, cells=[nix("a"), nix("d")])
    middle = await svc.add_cells(OWNER, notebook.id, [nix("b"), md("c")], index=1)
    end = await svc.add_cells(OWNER, notebook.id, [nix("e"), nix("f")])
    front = await svc.add_cells(OWNER, notebook.id, [nix("0")], index=0)
    assert all(isinstance(r, Insertion) for r in (middle, end, front))
    assert sources(await svc.get(OWNER, notebook.id)) == ["0", "a", "b", "c", "d", "e", "f"]
    assert (middle.revision, end.revision, front.revision) == (2, 3, 4)  # one revision per step


@scenario()
async def test_the_insertion_returns_the_new_cells_in_order_with_their_ids(svc, ctx):
    notebook = await svc.create(OWNER, cells=[nix("keep")])
    done = await svc.add_cells(OWNER, notebook.id, [nix("x"), md("y"), nix("z")])
    stored = await svc.get(OWNER, notebook.id)
    assert [c.source for c in done.cells] == ["x", "y", "z"]
    assert [c.id for c in done.cells] == ids(stored)[1:] and len(set(ids(stored))) == 4
    assert done.revision == stored.revision == 2 and done.updated_at >= notebook.updated_at


@scenario()
async def test_added_cells_are_validated_like_any_other_cell(svc, ctx):
    notebook = await svc.create(OWNER, cells=[nix("a")])
    cells = await svc.add_cells(OWNER, notebook.id, [nix("x\r\ny", json_output=True)])
    (cell,) = cells.cells
    assert cell.source == "x\ny" and cell.json_output is True and cell.kind is CellType.NIX


@scenario()
async def test_nothing_to_add_is_refused(svc, ctx):
    notebook = await svc.create(OWNER)
    with pytest.raises(InvalidNotebookError, match="no cells to add"):
        await svc.add_cells(OWNER, notebook.id, [])
    assert (await svc.get(OWNER, notebook.id)).revision == 1


@scenario()
async def test_one_bad_cell_means_none_are_added(svc, ctx):
    notebook = await svc.create(OWNER, cells=[nix("a")])
    for bad in (
        CellDraft("python", "x"),
        nix("has\x00nul"),
        CellDraft(CellType.NIX, "ok", mode="turbo"),
    ):
        with pytest.raises(InvalidNotebookError):
            await svc.add_cells(OWNER, notebook.id, [nix("good"), bad])
    after = await svc.get(OWNER, notebook.id)
    assert (after.revision, sources(after)) == (1, ["a"])


@scenario({"ARCHE_NOTEBOOKS_MAX_CELLS": "4"})
async def test_the_cell_limit_counts_every_added_cell_and_refuses_the_whole_batch(svc, ctx):
    notebook = await svc.create(OWNER, cells=[nix("a"), nix("b")])
    with pytest.raises(LimitExceededError, match="5 cells; the limit is 4"):
        await svc.add_cells(OWNER, notebook.id, [nix("1"), nix("2"), nix("3")])
    assert sources(await svc.get(OWNER, notebook.id)) == ["a", "b"]  # not even the first two
    await svc.add_cells(OWNER, notebook.id, [nix("1"), nix("2")])  # exactly at the limit


@scenario({"ARCHE_NOTEBOOKS_MAX_NOTEBOOK_BYTES": "10"})
async def test_the_size_limit_counts_the_bytes_of_all_the_added_cells(svc, ctx):
    notebook = await svc.create(OWNER, cells=[nix("1234")])
    with pytest.raises(LimitExceededError, match="notebook would be 12 bytes"):
        await svc.add_cells(OWNER, notebook.id, [nix("1234"), nix("1234")])
    await svc.add_cells(OWNER, notebook.id, [nix("123"), nix("123")])  # 10 bytes exactly
    assert len((await svc.get(OWNER, notebook.id)).cells) == 3


@scenario()
async def test_an_index_outside_the_notebook_adds_nothing(svc, ctx):
    notebook = await svc.create(OWNER, cells=[nix("a")])
    for index in (-1, 2):
        with pytest.raises(InvalidNotebookError, match="between 0 and 1"):
            await svc.add_cells(OWNER, notebook.id, [nix("x")], index=index)
    assert (await svc.get(OWNER, notebook.id)).revision == 1


@scenario()
async def test_a_stale_revision_refuses_the_batch_and_the_right_one_allows_it(svc, ctx):
    notebook = await svc.create(OWNER, cells=[nix("a")])
    await svc.update(OWNER, notebook.id, title="moved on")  # revision 2
    with pytest.raises(RevisionConflictError) as caught:
        await svc.add_cells(OWNER, notebook.id, [nix("x")], expected_revision=1)
    assert (caught.value.expected, caught.value.actual) == (1, 2)
    assert sources(await svc.get(OWNER, notebook.id)) == ["a"]
    done = await svc.add_cells(OWNER, notebook.id, [nix("x")], expected_revision=2)
    assert done.revision == 3


@scenario()
async def test_given_ids_are_kept_when_usable_and_repaired_when_repeated(svc, ctx):
    notebook = await svc.create(OWNER, cells=[CellDraft(CellType.NIX, "a", id="taken")])
    drafts = [
        CellDraft(CellType.NIX, "b", id="fresh"),
        CellDraft(CellType.NIX, "c", id="fresh"),  # repeats the one before it
        CellDraft(CellType.NIX, "d", id="taken"),  # repeats one already in the notebook
        CellDraft(CellType.NIX, "e", id="bad id!"),
    ]
    done = await svc.add_cells(OWNER, notebook.id, drafts)
    got = [c.id for c in done.cells]
    assert got[0] == "fresh" and len(set(got + ["taken"])) == 5
    assert "taken" not in got and "bad id!" not in got


@scenario()
async def test_a_batch_cannot_reach_another_owners_notebook(svc, ctx):
    theirs = await svc.create("alice", cells=[nix("a")])
    with pytest.raises(NotebookNotFoundError):
        await svc.add_cells(OWNER, theirs.id, [nix("x")])
    with pytest.raises(NotebookNotFoundError):
        await svc.add_cells(OWNER, "missing", [nix("x")])
    assert sources(await svc.get("alice", theirs.id)) == ["a"]


@scenario()
async def test_two_simultaneous_batches_from_one_revision_cannot_both_win(svc, ctx):
    notebook = await svc.create(OWNER, cells=[nix("a")])
    results = await asyncio.gather(
        *(
            svc.add_cells(OWNER, notebook.id, [nix(f"{n}a"), nix(f"{n}b")], expected_revision=1)
            for n in range(6)
        ),
        return_exceptions=True,
    )
    wins = [r for r in results if isinstance(r, Insertion)]
    assert len(wins) == 1 and all(
        isinstance(r, RevisionConflictError) for r in results if r not in wins
    )
    after = await svc.get(OWNER, notebook.id)
    assert after.revision == 2 and len(after.cells) == 3


@scenario()
async def test_editing_a_cell_changes_only_what_was_given(svc, ctx):
    notebook = await svc.create(OWNER, cells=[nix("1", json_output=True)])
    cell = notebook.cells[0]
    change = await svc.update_cell(
        OWNER, notebook.id, cell.id, CellPatch(source="2", mode=EvalMode.INSTANTIATE)
    )
    assert (change.cell.source, change.cell.mode, change.cell.json_output) == (
        "2",
        EvalMode.INSTANTIATE,
        True,
    )
    assert change.revision == 2
    meta = await svc.update_cell(OWNER, notebook.id, cell.id, CellPatch(metadata={"hidden": True}))
    assert meta.cell.metadata == {"hidden": True} and meta.cell.source == "2"


@scenario()
async def test_an_edit_that_changes_nothing_keeps_the_revision(svc, ctx):
    notebook = await svc.create(OWNER, cells=[nix("1")])
    change = await svc.update_cell(OWNER, notebook.id, notebook.cells[0].id, CellPatch(source="1"))
    assert change.revision == 1 and (await svc.get(OWNER, notebook.id)).revision == 1


@scenario()
async def test_editing_keeps_the_output_but_turning_a_cell_into_markdown_drops_it(svc, ctx):
    notebook = await svc.create(OWNER, cells=[nix("1 + 1", mode=EvalMode.INSTANTIATE)])
    cid = notebook.cells[0].id
    await svc.run_cell(OWNER, notebook.id, cid)
    edited = await svc.update_cell(OWNER, notebook.id, cid, CellPatch(source="1 + 1 "))
    assert edited.cell.outputs and edited.cell.execution_count == 1  # like Jupyter: outputs stay
    text = await svc.update_cell(OWNER, notebook.id, cid, CellPatch(kind=CellType.MARKDOWN))
    cell = text.cell
    assert (
        cell.kind,
        cell.outputs,
        cell.last_run,
        cell.execution_count,
        cell.mode,
        cell.json_output,
    ) == (CellType.MARKDOWN, (), None, None, EvalMode.EVAL, False)


@scenario()
async def test_cells_can_be_moved_and_deleted_and_order_stays_consistent(svc, ctx):
    notebook = await svc.create(OWNER, cells=[nix("a"), nix("b"), nix("c"), nix("d")])
    a, b, c, d = ids(notebook)
    moved = await svc.move_cell(OWNER, notebook.id, d, 0)
    assert moved.cell.id == d and moved.revision == 2
    assert sources(await svc.get(OWNER, notebook.id)) == ["d", "a", "b", "c"]
    same = await svc.move_cell(OWNER, notebook.id, d, 0)  # already there
    assert same.revision == 2
    await svc.move_cell(OWNER, notebook.id, a, 3)
    assert sources(await svc.get(OWNER, notebook.id)) == ["d", "b", "c", "a"]
    deleted = await svc.delete_cell(OWNER, notebook.id, b)
    assert deleted.cell is None and deleted.revision == 4
    await svc.add_cell(OWNER, notebook.id, nix("e"), index=1)
    assert sources(await svc.get(OWNER, notebook.id)) == ["d", "e", "c", "a"]


@scenario()
async def test_unknown_cells_are_reported_as_such(svc, ctx):
    notebook = await svc.create(OWNER, cells=[nix()])
    for action in (
        svc.update_cell(OWNER, notebook.id, "ghost", CellPatch(source="x")),
        svc.delete_cell(OWNER, notebook.id, "ghost"),
        svc.move_cell(OWNER, notebook.id, "ghost", 0),
        svc.run_cell(OWNER, notebook.id, "ghost"),
        svc.clear_outputs(OWNER, notebook.id, "ghost"),
    ):
        with pytest.raises(CellNotFoundError, match="ghost"):
            await action
    assert (await svc.get(OWNER, notebook.id)).revision == 1


@scenario()
async def test_every_cell_edit_can_demand_the_revision_it_was_based_on(svc, ctx):
    notebook = await svc.create(OWNER, cells=[nix("a"), nix("b")])
    first, second = ids(notebook)
    await svc.add_cell(OWNER, notebook.id, nix("c"))  # now at revision 2
    stale = [
        svc.add_cell(OWNER, notebook.id, nix("x"), expected_revision=1),
        svc.update_cell(OWNER, notebook.id, first, CellPatch(source="x"), expected_revision=1),
        svc.delete_cell(OWNER, notebook.id, first, expected_revision=1),
        svc.move_cell(OWNER, notebook.id, second, 0, expected_revision=1),
    ]
    for action in stale:
        with pytest.raises(RevisionConflictError):
            await action
    after = await svc.get(OWNER, notebook.id)
    assert after.revision == 2 and sources(after) == ["a", "b", "c"]
    await svc.delete_cell(OWNER, notebook.id, first, expected_revision=2)


@scenario()
async def test_two_simultaneous_edits_from_the_same_revision_cannot_both_win(svc, ctx):
    notebook = await svc.create(OWNER, cells=[nix("a")])
    results = await asyncio.gather(
        *(svc.add_cell(OWNER, notebook.id, nix(str(n)), expected_revision=1) for n in range(8)),
        return_exceptions=True,
    )
    wins = [r for r in results if not isinstance(r, Exception)]
    assert len(wins) == 1 and all(
        isinstance(r, RevisionConflictError) for r in results if r not in wins
    )
    after = await svc.get(OWNER, notebook.id)
    assert after.revision == 2 and len(after.cells) == 2


# -- running ------------------------------------------------------------------------------
@scenario()
async def test_running_a_cell_saves_its_output_telemetry_and_a_number(svc, ctx):
    notebook = await svc.create(OWNER, cells=[nix("let x = 2; in x * 21"), md()])
    run = await svc.run_cell(OWNER, notebook.id, notebook.cells[0].id)
    assert run.stored and run.execution.stdout == "42\n"
    cell = run.cell
    assert (cell.execution_count, [(o.stream, o.text) for o in cell.outputs]) == (
        1,
        [("stdout", "42\n")],
    )
    assert (
        cell.last_run.ok and cell.last_run.runner == "simulated" and cell.last_run.duration_ms >= 0
    )
    stored = (await svc.get(OWNER, notebook.id)).cells[0]
    assert stored == cell


@scenario()
async def test_saving_a_run_does_not_change_the_revision_so_running_never_blocks_editing(svc, ctx):
    notebook = await svc.create(OWNER, cells=[nix()])
    await svc.run_cell(OWNER, notebook.id, notebook.cells[0].id)
    after = await svc.get(OWNER, notebook.id)
    assert after.revision == 1
    await svc.update_cell(
        OWNER, notebook.id, after.cells[0].id, CellPatch(source="2"), expected_revision=1
    )


@scenario()
async def test_each_run_replaces_the_output_and_takes_the_next_number(svc, ctx):
    notebook = await svc.create(OWNER, cells=[nix("1 + 1"), nix('"hello"')])
    a, b = ids(notebook)
    await svc.run_cell(OWNER, notebook.id, a)
    await svc.run_cell(OWNER, notebook.id, b)
    again = await svc.run_cell(OWNER, notebook.id, a)
    assert again.cell.execution_count == 3 and len(again.cell.outputs) == 1
    assert (await svc.get(OWNER, notebook.id)).execution_counter == 3


@scenario()
async def test_simultaneous_runs_get_distinct_numbers(svc, ctx):
    notebook = await svc.create(OWNER, cells=[nix("1 + 1") for _ in range(6)])
    runs = await asyncio.gather(*(svc.run_cell(OWNER, notebook.id, cid) for cid in ids(notebook)))
    assert sorted(r.cell.execution_count for r in runs) == [1, 2, 3, 4, 5, 6]


@scenario()
async def test_a_failing_cell_saves_its_error_and_exit_code(svc, ctx):
    notebook = await svc.create(OWNER, cells=[nix("this is not nix")])
    run = await svc.run_cell(OWNER, notebook.id, notebook.cells[0].id)
    assert run.stored and run.cell.last_run.exit_code == 1 and not run.cell.last_run.ok
    assert [o.stream for o in run.cell.outputs] == ["stderr"]


@scenario()
async def test_a_timed_out_run_is_saved_with_no_exit_code(svc, ctx):
    notebook = await svc.create(OWNER, cells=[nix()])
    timed_out = Execution("fake", "cmd", "", "", None, 10000.0, timed_out=True)
    svc.use_runner(FakeRunner(timed_out))
    run = await svc.run_cell(OWNER, notebook.id, notebook.cells[0].id)
    assert (
        run.cell.last_run.timed_out
        and run.cell.last_run.exit_code is None
        and not run.cell.last_run.ok
    )
    assert run.cell.outputs == ()


@scenario()
async def test_what_the_runner_is_asked_to_run_comes_from_the_cell(svc, ctx):
    fake = FakeRunner()
    svc.use_runner(fake)
    notebook = await svc.create(
        OWNER,
        cells=[
            nix("derivation {}", mode=EvalMode.INSTANTIATE, json_output=True),
            CellDraft(CellType.BASH, "echo hi"),
        ],
    )
    await svc.run_cell(OWNER, notebook.id, notebook.cells[0].id, timeout=3.5)
    await svc.run_cell(OWNER, notebook.id, notebook.cells[1].id)
    first, second = fake.requests
    assert (first.code, str(first.kind), first.mode, first.json_output, first.timeout) == (
        "derivation {}",
        "nix",
        EvalMode.INSTANTIATE,
        True,
        3.5,
    )
    assert (second.code, str(second.kind), second.timeout) == ("echo hi", "bash", None)


@scenario()
async def test_markdown_cells_cannot_be_run(svc, ctx):
    notebook = await svc.create(OWNER, cells=[md()])
    with pytest.raises(InvalidNotebookError, match="markdown"):
        await svc.run_cell(OWNER, notebook.id, notebook.cells[0].id)


@scenario()
async def test_running_needs_a_runner(svc, ctx):
    svc.use_runner(None)
    notebook = await svc.create(OWNER, cells=[nix()])
    with pytest.raises(NotebooksUnavailableError, match="no runner"):
        await svc.run_cell(OWNER, notebook.id, notebook.cells[0].id)


@scenario()
async def test_a_runner_error_passes_through_and_saves_nothing(svc, ctx):
    svc.use_runner(FakeRunner(error=RunnerBusyError("too many cells")))
    notebook = await svc.create(OWNER, cells=[nix()])
    with pytest.raises(RunnerBusyError):
        await svc.run_cell(OWNER, notebook.id, notebook.cells[0].id)
    after = (await svc.get(OWNER, notebook.id)).cells[0]
    assert after.outputs == () and after.execution_count is None


@scenario()
async def test_a_run_is_not_saved_if_the_cell_was_edited_while_it_ran(svc, ctx):
    notebook = await svc.create(OWNER, cells=[nix("old")])
    cid = notebook.cells[0].id

    async def edit_meanwhile():
        await svc.update_cell(OWNER, notebook.id, cid, CellPatch(source="new"))

    svc.use_runner(FakeRunner(during=edit_meanwhile))
    run = await svc.run_cell(OWNER, notebook.id, cid)
    assert run.stored is False and run.execution.stdout == "out\n"
    after = (await svc.get(OWNER, notebook.id)).cells[0]
    assert (after.source, after.outputs, after.execution_count) == ("new", (), None)


@scenario()
async def test_a_run_of_a_cell_deleted_meanwhile_is_simply_not_saved(svc, ctx):
    notebook = await svc.create(OWNER, cells=[nix(), nix()])
    cid = notebook.cells[0].id

    async def delete_meanwhile():
        await svc.delete_cell(OWNER, notebook.id, cid)

    svc.use_runner(FakeRunner(during=delete_meanwhile))
    assert (await svc.run_cell(OWNER, notebook.id, cid)).stored is False


@scenario({"ARCHE_NOTEBOOKS_STORE_OUTPUTS": "false"})
async def test_saving_outputs_can_be_switched_off(svc, ctx):
    notebook = await svc.create(OWNER, cells=[nix("1 + 1")])
    run = await svc.run_cell(OWNER, notebook.id, notebook.cells[0].id)
    assert run.stored is False and run.execution.stdout == "2\n"
    assert (await svc.get(OWNER, notebook.id)).cells[0].outputs == ()


@scenario({"ARCHE_NOTEBOOKS_MAX_OUTPUT_BYTES": "5"})
async def test_saved_output_is_cut_at_the_limit_without_splitting_a_character(svc, ctx):
    svc.use_runner(FakeRunner(Execution("fake", "c", "abcdéf\n", "ééé", 0, 1.0)))
    notebook = await svc.create(OWNER, cells=[nix()])
    run = await svc.run_cell(OWNER, notebook.id, notebook.cells[0].id)
    assert [(o.stream, o.text) for o in run.cell.outputs] == [("stdout", "abcd"), ("stderr", "éé")]


@scenario()
async def test_outputs_can_be_cleared_for_one_cell_or_the_whole_notebook(svc, ctx):
    notebook = await svc.create(OWNER, cells=[nix("1 + 1"), nix("1 + 1")])
    for cid in ids(notebook):
        await svc.run_cell(OWNER, notebook.id, cid)
    first, second = ids(notebook)
    assert await svc.clear_outputs(OWNER, notebook.id, first) == 1
    cells = {c.id: c for c in (await svc.get(OWNER, notebook.id)).cells}
    assert cells[first].outputs == () and cells[second].outputs
    assert await svc.clear_outputs(OWNER, notebook.id) == 1  # the other one still had output
    assert await svc.clear_outputs(OWNER, notebook.id) == 0  # now there is nothing left
    assert all(
        c.outputs == () and c.execution_count is None
        for c in (await svc.get(OWNER, notebook.id)).cells
    )


# -- export and import --------------------------------------------------------------------
async def rich(svc):
    notebook = await svc.create(
        OWNER,
        title="Rich notebook",
        tags=["nix", "demo"],
        cells=[
            md("# Heading\n\ntext"),
            nix("let x = 2; in x * 21"),
            CellDraft(CellType.BASH, "echo hello"),
        ],
    )
    await svc.run_cell(OWNER, notebook.id, notebook.cells[1].id)
    return await svc.get(OWNER, notebook.id)


@scenario()
async def test_every_format_round__trips_through_the_service_with_detection(svc, ctx):
    original = await rich(svc)
    for name in ("ipynb", "json", "nix"):
        exported = await svc.export(OWNER, original.id, name)
        assert exported.filename == f"Rich-notebook.{name}"
        copy, warnings = await svc.import_notebook(OWNER, exported.content)  # no format given
        assert warnings == () and copy.id != original.id
        assert (copy.title, copy.tags) == ("Rich notebook", ("demo", "nix"))
        assert [(c.kind, c.source) for c in copy.cells] == [
            (c.kind, c.source) for c in original.cells
        ]
        outputs_kept = name in ("ipynb", "json")
        assert bool(copy.cells[1].outputs) is outputs_kept


@scenario()
async def test_ipynb_and_json_keep_run_state_and_numbering_continues_after_import(svc, ctx):
    original = await rich(svc)
    for name in ("ipynb", "json"):
        copy, _ = await svc.import_notebook(
            OWNER, (await svc.export(OWNER, original.id, name)).content
        )
        ran = copy.cells[1]
        assert ran.execution_count == 1 and ran.outputs == original.cells[1].outputs
        assert ran.last_run == original.cells[1].last_run
        assert copy.execution_counter == 1
        again = await svc.run_cell(OWNER, copy.id, ran.id)
        assert again.cell.execution_count == 2


@scenario()
async def test_export_names_the_file_after_the_title_in_any_script(svc, ctx):
    notebook = await svc.create(OWNER, title="یادگیری نیکس / v2?")
    name = (await svc.export(OWNER, notebook.id, "nix")).filename
    assert name == "یادگیری-نیکس-v2.nix"
    empty = await svc.create(OWNER, title="???")
    assert (await svc.export(OWNER, empty.id, "json")).filename == "notebook.json"


@scenario()
async def test_an_unknown_format_is_refused_when_exporting_or_importing(svc, ctx):
    notebook = await svc.create(OWNER)
    with pytest.raises(UnknownFormatError, match="ipynb, json, nix"):
        await svc.export(OWNER, notebook.id, "pdf")
    with pytest.raises(UnknownFormatError):
        await svc.import_notebook(OWNER, "1", format="pdf")
    shouted = await svc.export(OWNER, notebook.id, "IPYNB")  # case does not matter
    assert shouted.filename.endswith(".ipynb")


@scenario()
async def test_a_plain_nix_file_imports_as_one_cell_titled_after_the_file(svc, ctx):
    copy, warnings = await svc.import_notebook(
        OWNER, "{ pkgs }:\npkgs.hello\n", filename="notes/My shell.nix"
    )
    assert warnings == () and copy.title == "My shell"
    assert [(c.kind, c.source) for c in copy.cells] == [(CellType.NIX, "{ pkgs }:\npkgs.hello")]
    anonymous, _ = await svc.import_notebook(OWNER, "1 + 1")
    assert anonymous.title == "Imported notebook"


@scenario()
async def test_a_given_title_beats_the_files_own(svc, ctx):
    original = await rich(svc)
    content = (await svc.export(OWNER, original.id, "json")).content
    assert (await svc.import_notebook(OWNER, content, title="Mine"))[0].title == "Mine"
    assert (await svc.import_notebook(OWNER, content))[0].title == "Rich notebook"


@scenario()
async def test_the_file_extension_decides_between_formats_and_a_json_may_hold_either_kind(svc, ctx):
    original = await rich(svc)
    ipynb = (await svc.export(OWNER, original.id, "ipynb")).content
    native = (await svc.export(OWNER, original.id, "json")).content
    for content in (ipynb, native):
        copy, _ = await svc.import_notebook(OWNER, content, filename="whatever.json")
        assert copy.title == "Rich notebook" and len(copy.cells) == 3
    with pytest.raises(ImportFormatError, match="not valid JSON"):
        await svc.import_notebook(OWNER, "not json at all", filename="broken.ipynb")
    with pytest.raises(ImportFormatError, match="not valid JSON"):
        await svc.import_notebook(OWNER, "{ pkgs }: 1", filename="data.json")
    as_nix, _ = await svc.import_notebook(OWNER, ipynb, filename="strange.nix")  # the name wins
    assert len(as_nix.cells) == 1 and as_nix.cells[0].source.startswith("{")


@scenario()
async def test_a_stated_format_is_trusted_over_the_content(svc, ctx):
    with pytest.raises(ImportFormatError):
        await svc.import_notebook(OWNER, "1 + 1", format="ipynb")
    with pytest.raises(ImportFormatError, match="marker"):
        await svc.import_notebook(OWNER, '{"nbformat": 4, "cells": []}', format="json")


@scenario()
async def test_a_foreign_notebook_comes_in_with_warnings_not_mislabelled_code(svc, ctx):
    python = json.dumps(
        {
            "nbformat": 4,
            "metadata": {"kernelspec": {"language": "python", "name": "python3"}},
            "cells": [
                {"cell_type": "code", "source": "print(1)", "metadata": {}, "outputs": []},
                {"cell_type": "markdown", "source": "# hi", "metadata": {}},
            ],
        }
    )
    copy, warnings = await svc.import_notebook(OWNER, python, filename="analysis.ipynb")
    assert warnings == ("1 python code cell(s) were kept as markdown code blocks",)
    assert [c.kind for c in copy.cells] == [
        CellType.MARKDOWN,
        CellType.MARKDOWN,
    ] and copy.title == "analysis"


@scenario()
async def test_imported_cell_ids_are_kept_when_usable_and_repaired_when_not(svc, ctx):
    document = {
        "nbformat": 4,
        "metadata": {},
        "cells": [
            {"cell_type": "markdown", "id": "good-id", "source": "a", "metadata": {}},
            {"cell_type": "markdown", "id": "good-id", "source": "b", "metadata": {}},
            {"cell_type": "markdown", "id": "bad id!", "source": "c", "metadata": {}},
            {"cell_type": "markdown", "source": "d", "metadata": {}},
        ],
    }
    copy, _ = await svc.import_notebook(OWNER, json.dumps(document))
    assert copy.cells[0].id == "good-id" and len(set(ids(copy))) == 4
    assert "bad id!" not in ids(copy)


@scenario({"ARCHE_NOTEBOOKS_MAX_IMPORT_BYTES": "20"})
async def test_a_file_over_the_import_limit_is_refused_before_it_is_parsed(svc, ctx):
    with pytest.raises(LimitExceededError, match="21 bytes"):
        await svc.import_notebook(OWNER, "x" * 21)
    await svc.import_notebook(OWNER, "x" * 20)


@scenario()
async def test_an_import_that_breaks_a_rule_creates_nothing(svc, ctx):
    ctx.settings.set("notebooks_max_cells", 1)
    text = "# %% nix\n1\n# %% nix\n2\n"
    with pytest.raises(LimitExceededError, match="2 cells"):
        await svc.import_notebook(OWNER, text)
    assert (await svc.list(OWNER)).total == 0


@scenario()
async def test_the_formats_can_be_listed(svc, ctx):
    assert [(f.name, f.extension) for f in svc.formats()] == [
        ("ipynb", ".ipynb"),
        ("json", ".json"),
        ("nix", ".nix"),
    ]


# -- tags and search ----------------------------------------------------------------------
@scenario()
async def test_tags_are_counted_and_follow_their_notebooks(svc, ctx):
    a = await svc.create(OWNER, tags=["nix", "flakes"])
    await svc.create(OWNER, tags=["nix"])
    await svc.create("other", tags=["nix", "private"])
    assert [(t.tag, t.count) for t in await svc.tags(OWNER)] == [("nix", 2), ("flakes", 1)]
    await svc.update(OWNER, a.id, tags=["python"])
    assert [(t.tag, t.count) for t in await svc.tags(OWNER)] == [("nix", 1), ("python", 1)]


@scenario()
async def test_searching_finds_titles_tags_and_cell_text_across_notebooks(svc, ctx):
    a = await svc.create(
        OWNER,
        title="Flake notes",
        tags=["nix"],
        cells=[md("about flakes"), nix("let flake = 1; in flake")],
    )
    await svc.create(OWNER, title="Other", cells=[CellDraft(CellType.BASH, "nix flake check")])
    await svc.create("someone", title="Flake secrets", cells=[nix("flake")])
    hits = await svc.search(OWNER, "flake")
    assert [(h.match, h.notebook_id == a.id) for h in hits][:1] == [("title", True)]
    assert {h.notebook_title for h in hits} == {"Flake notes", "Other"} and len(hits) == 4
    assert [h.kind for h in await svc.search(OWNER, "flake", kind="bash")] == [CellType.BASH]
    assert [h.match for h in await svc.search(OWNER, "", tag="NIX")] == ["tag"]
    assert await svc.search(OWNER, "FLAKE  check") != ()  # extra spaces and case do not matter


@scenario({"ARCHE_NOTEBOOKS_MAX_PAGE_SIZE": "2"})
async def test_search_results_are_capped_by_the_page_limit(svc, ctx):
    await svc.create(OWNER, cells=[nix("needle") for _ in range(5)])
    assert len(await svc.search(OWNER, "needle")) == 2
    assert len(await svc.search(OWNER, "needle", limit=1)) == 1
    assert len(await svc.search(OWNER, "needle", limit=99)) == 2


@scenario()
async def test_a_search_needs_something_to_look_for_and_is_bounded(svc, ctx):
    for arguments in (
        {"query": ""},
        {"query": "   "},
        {"query": "a " * 11},
        {"query": "x" * 201},
        {"query": "x", "kind": "python"},
        {"query": "x", "limit": 0},
    ):
        with pytest.raises(InvalidNotebookError):
            await svc.search(OWNER, **arguments)
    assert await svc.search(OWNER, "a " * 10) == ()  # ten words is fine


# -- the real thing -----------------------------------------------------------------------
@scenario(
    {
        "ARCHE_RUNNER_MODE": "auto",
        "ARCHE_RUNNER_BASH_ENABLED": "true",
        "ARCHE_RUNNER_SANDBOX": "none",
    }
)
async def test_a_real_bash_cell_runs_and_its_output_is_stored_with_the_notebook(svc, ctx):
    import shutil

    if shutil.which("bash") is None:
        pytest.skip("bash is not installed")
    notebook = await svc.create(
        OWNER, cells=[CellDraft(CellType.BASH, "echo $((6 * 7)); echo oops >&2; exit 3")]
    )
    run = await svc.run_cell(OWNER, notebook.id, notebook.cells[0].id)
    assert run.stored and run.cell.last_run.runner == "subprocess"
    assert [(o.stream, o.text) for o in run.cell.outputs] == [
        ("stdout", "42\n"),
        ("stderr", "oops\n"),
    ]
    assert run.cell.last_run.exit_code == 3 and not run.cell.last_run.ok
    saved = (await svc.get(OWNER, notebook.id)).cells[0]
    assert saved == run.cell and saved.last_run.duration_ms > 0


# -- erasing an owner (an account was deleted) ---------------------------------------------
@scenario()
async def test_erasing_an_owner_removes_all_their_notebooks_and_nobody_elses(svc, ctx):
    await svc.create("alice", title="a1", tags=["x"], cells=[nix(), nix()])
    await svc.create("alice", title="a2", cells=[nix()])
    keep = await svc.create("bob", title="b1", tags=["x"], cells=[nix()])
    assert await svc.erase_owner("alice") == 2
    assert (await svc.list("alice")).total == 0 and await svc.tags("alice") == ()
    assert await svc.erase_owner("alice") == 0 and await svc.erase_owner("nobody") == 0
    assert (await svc.get("bob", keep.id)).title == "b1"
    assert [(t.tag, t.count) for t in await svc.tags("bob")] == [("x", 1)]
    assert (svc.stats().notebooks, svc.stats().cells) == (
        1,
        1,
    )  # no cell is left without a notebook
