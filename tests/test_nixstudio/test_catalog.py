"""The catalog: entry rules, the curated content, browsing, injecting and what it teaches the
simulated runner. Injection runs on the real stack (database, notebooks, runner)."""

import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest

from arche.engine.presets import standard
from arche.ext.database import DatabaseApi
from arche.settings import EnvSource, SettingsApi
from nixstudio.catalog import (
    ENTRIES,
    BuiltinSource,
    CatalogApi,
    CatalogConfig,
    CatalogProtocol,
    CatalogService,
    CatalogSettings,
    CatalogUnavailableError,
    Entry,
    EntryCell,
    EntryNotFoundError,
    InvalidCatalogRequestError,
    InvalidEntryError,
    Level,
    Needs,
    curated_scripts,
    scripts_for,
    validate_entry,
)
from nixstudio.closure import sample_names as closure_samples
from nixstudio.diff import sample_names as diff_samples
from nixstudio.notebooks import (
    CellDraft,
    CellType,
    InvalidNotebookError,
    LimitExceededError,
    NotebooksApi,
    NotebooksProtocol,
    RevisionConflictError,
)
from nixstudio.runner import (
    CellKind,
    EvalMode,
    Limits,
    RunnerApi,
    RunRequest,
    SimulatedRunner,
)

OWNER = "demo"


def run(coro):
    return asyncio.run(coro)


def make_entry(**changes):
    """A small valid entry; tests change one thing at a time."""
    base = Entry(
        id="sample-entry",
        title="A sample",
        summary="Shows something.",
        level=Level.BEGINNER,
        needs=Needs.PURE,
        tags=("basics",),
        cells=(
            EntryCell(CellType.MARKDOWN, "# Sample"),
            EntryCell(CellType.NIX, "1 + 1", expected="2\n"),
        ),
    )
    return replace(base, **changes)


class ListSource:
    def __init__(self, *entries, name="test"):
        self.name, self._entries = name, entries

    def entries(self):
        return self._entries


def service(*entries, **settings):
    config = CatalogConfig(SimpleNamespace(**settings) if settings else None)
    return CatalogService(config, [ListSource(*entries)])


# -- the rules every entry must follow ------------------------------------------------------
def test_a_well_formed_entry_is_accepted():
    validate_entry(make_entry())


@pytest.mark.parametrize(
    "changes,message",
    [
        ({"id": "Has Spaces"}, "lowercase words joined by dashes"),
        ({"id": "trailing-"}, "lowercase words joined by dashes"),
        ({"id": ""}, "lowercase words joined by dashes"),
        ({"title": "  "}, "a title and a summary"),
        ({"summary": ""}, "a title and a summary"),
        ({"cells": ()}, "at least one cell"),
        ({"cells": (EntryCell(CellType.MARKDOWN, "# only text"),)}, "can be run"),
        ({"tags": ()}, "tags must be given"),
        ({"tags": ("a", "a")}, "must not repeat"),
        ({"tags": ("Not A Slug",)}, "lowercase words"),
        ({"cells": (EntryCell(CellType.NIX, "  "),)}, "cell 1 is empty"),
        ({"related": ("sample-entry",)}, "related to itself"),
    ],
)
def test_an_entry_that_breaks_a_rule_is_refused_with_its_id_and_the_reason(changes, message):
    with pytest.raises(InvalidEntryError, match=message) as caught:
        validate_entry(make_entry(**changes))
    # the message always names the entry, so a curator can find it
    assert repr(changes.get("id", "sample-entry")) in str(caught.value)


def test_an_expected_output_belongs_to_an_evaluation_only():
    text = EntryCell(CellType.MARKDOWN, "# hi", expected="x")
    derivation = EntryCell(CellType.NIX, "derivation {}", EvalMode.INSTANTIATE, expected="x")
    for bad in (text, derivation):
        cells = (EntryCell(CellType.NIX, "1"), bad)
        with pytest.raises(InvalidEntryError, match="expected output but is not an evaluation"):
            validate_entry(make_entry(cells=cells))


def test_a_pure_entry_must_not_import_nixpkgs_and_a_nixpkgs_entry_must():
    uses = (EntryCell(CellType.NIX, "(import <nixpkgs> {}).hello"),)
    with pytest.raises(InvalidEntryError, match="pure entry must not import"):
        validate_entry(make_entry(cells=uses, needs=Needs.PURE))
    validate_entry(make_entry(cells=uses, needs=Needs.NIXPKGS))
    with pytest.raises(InvalidEntryError, match="must import it"):
        validate_entry(make_entry(needs=Needs.NIXPKGS))


def test_the_levels_are_ordered_easiest_first():
    assert [level.rank for level in Level] == [0, 1, 2]
    assert [str(level) for level in Level] == ["beginner", "intermediate", "advanced"]


# -- loading sources ------------------------------------------------------------------------
def test_a_bad_entry_stops_the_catalog_from_loading_at_all():
    with pytest.raises(InvalidEntryError):
        service(make_entry(), make_entry(id="broken", cells=()))


def test_the_same_id_twice_is_an_error_so_one_source_cannot_shadow_another():
    config = CatalogConfig(None)
    with pytest.raises(InvalidEntryError, match="defined twice.*'second'"):
        CatalogService(
            config,
            [ListSource(make_entry(), name="first"), ListSource(make_entry(), name="second")],
        )


def test_related_entries_must_exist():
    with pytest.raises(InvalidEntryError, match="related to unknown 'ghost'"):
        service(make_entry(related=("ghost",)))
    ok = service(make_entry(), make_entry(id="other", related=("sample-entry",)))
    assert ok.get("other").related == ("sample-entry",)


def test_several_sources_are_merged_and_named_in_the_status():
    config = CatalogConfig(None)
    merged = CatalogService(
        config,
        [ListSource(make_entry(), name="one"), ListSource(make_entry(id="two"), name="two")],
    )
    assert merged.status().sources == ("one", "two") and merged.status().entries == 2


# -- the curated content --------------------------------------------------------------------
def test_the_builtin_catalog_has_thirteen_valid_entries_across_all_levels():
    entries = list(BuiltinSource().entries())
    assert len(entries) == len(ENTRIES) == 13
    assert len({e.id for e in entries}) == 13
    assert {e.level for e in entries} == set(Level)
    assert {e.needs for e in entries} == set(Needs)
    for entry in entries:
        validate_entry(entry)


def test_every_entry_links_to_closure_and_diff_samples_that_exist():
    for entry in ENTRIES:
        if entry.closure is not None:
            assert entry.closure.removeprefix("sample:") in closure_samples(), entry.id
        if entry.diff is not None:
            assert len(entry.diff) == 2
            assert all(p.removeprefix("sample:") in diff_samples() for p in entry.diff), entry.id


def test_every_entry_explains_before_it_asks():
    # the first cell of each entry is text: a person reads before running anything
    assert all(entry.cells[0].kind is CellType.MARKDOWN for entry in ENTRIES)


def test_the_builtin_service_loads_without_any_other_module():
    svc = CatalogService(CatalogConfig(None), [BuiltinSource()])
    status = svc.status()
    assert (status.entries, status.tags, status.sources) == (13, 15, ("builtin",))
    assert status.can_inject is False and status.simulated_answers == 10


# -- browsing -------------------------------------------------------------------------------
@pytest.fixture
def curated():
    return CatalogService(CatalogConfig(None), [BuiltinSource()])


def ids(page):
    return [item.id for item in page.items]


def test_entries_come_easiest_first_then_by_title(curated):
    page = curated.search(limit=100)
    assert page.total == 13
    ranks = [item.level.rank for item in page.items]
    assert ranks == sorted(ranks)
    beginners = [i for i in page.items if i.level is Level.BEGINNER]
    assert [i.title.casefold() for i in beginners] == sorted(i.title.casefold() for i in beginners)


def test_a_summary_describes_an_entry_without_its_cells(curated):
    summary = next(i for i in curated.search(limit=100).items if i.id == "override-attrs")
    assert (summary.level, summary.needs) == (Level.ADVANCED, Needs.NIXPKGS)
    assert summary.has_closure and summary.has_diff and summary.runnable_count == 1
    assert "cells" not in summary.to_dict() and summary.to_dict()["tags"][0] == "nixpkgs"


def test_every_word_of_the_query_must_match_in_any_part_of_the_entry(curated):
    assert "hashing" in ids(curated.search("hash"))
    assert ids(curated.search("DERIVATION fixed")) == ["fixed-output"]
    assert curated.search("hash zzzz-not-there").total == 0
    assert curated.search("  ").total == 13  # nothing to match: everything


def test_the_query_looks_into_the_cell_text_too(curated):
    hits = ids(curated.search("compareVersions"))
    assert "names-and-versions" in hits


def test_filters_narrow_by_tag_level_and_need(curated):
    assert curated.search(tag="closure").total == 1
    assert curated.search(tag="  Fixed Output ").total == 1  # spaces and case are normalised
    assert {i.level for i in curated.search(level="advanced").items} == {Level.ADVANCED}
    assert {i.needs for i in curated.search(needs=" NIXPKGS ").items} == {Needs.NIXPKGS}
    both = curated.search(level="beginner", needs="nixpkgs")
    assert ids(both) == ["run-command"]
    assert curated.search(tag="nope").total == 0


@pytest.mark.parametrize("arguments", [{"level": "expert"}, {"needs": "internet"}])
def test_an_unknown_level_or_need_names_the_valid_ones(curated, arguments):
    with pytest.raises(InvalidCatalogRequestError, match="must be one of"):
        curated.search(**arguments)


def test_paging_slices_and_still_reports_the_total(curated):
    first, rest = curated.search(limit=5), curated.search(limit=5, offset=5)
    assert (first.total, first.limit, first.offset, len(first.items)) == (13, 5, 0, 5)
    assert not set(ids(first)) & set(ids(rest))
    assert curated.search(limit=5, offset=99).items == ()


def test_page_size_defaults_and_clamps_from_settings():
    svc = CatalogService(
        CatalogConfig(SimpleNamespace(catalog_default_page_size=4, catalog_max_page_size=6)),
        [BuiltinSource()],
    )
    assert svc.search().limit == 4 and svc.search(limit=500).limit == 6
    # a default above the maximum is clamped
    big = CatalogService(
        CatalogConfig(SimpleNamespace(catalog_default_page_size=50, catalog_max_page_size=6)),
        [BuiltinSource()],
    )
    assert big.search().limit == 6


def test_bad_paging_is_refused(curated):
    with pytest.raises(InvalidCatalogRequestError, match="limit"):
        curated.search(limit=0)
    with pytest.raises(InvalidCatalogRequestError, match="offset"):
        curated.search(offset=-1)


def test_an_entry_is_read_by_id_with_every_cell_and_where_it_leads(curated):
    entry = curated.get("why-builds-differ")
    assert entry.diff == ("sample:hello", "sample:hello-patched")
    data = entry.to_dict()
    assert data["diff"] == ["sample:hello", "sample:hello-patched"] and data["closure"] is None
    assert [c["kind"] for c in data["cells"]][0] == "markdown" and data["related"]
    with pytest.raises(EntryNotFoundError, match="no catalog entry 'nope'"):
        curated.get("nope")


def test_tags_are_counted_most_used_first_then_alphabetically(curated):
    counts = [(t.tag, t.count) for t in curated.tags()]
    assert counts[0] == ("derivation", 9) and counts[1] == ("nixpkgs", 4)
    assert counts == sorted(counts, key=lambda item: (-item[1], item[0]))
    assert len(counts) == 15


# -- what the catalog teaches the simulated runner ------------------------------------------
def test_only_plain_evaluations_with_an_expected_output_become_scripts():
    ok = EntryCell(CellType.NIX, "1  +\n  1", expected="2\n")
    skipped = [
        EntryCell(CellType.NIX, "no expected output"),
        EntryCell(CellType.NIX, "{ a = 1; }", json_output=True, expected='{"a":1}\n'),
        EntryCell(CellType.MARKDOWN, "# text"),
        EntryCell(CellType.NIX, "derivation {}", EvalMode.INSTANTIATE),
    ]
    found = scripts_for([make_entry(cells=(ok, *skipped))])
    assert found == {(CellKind.NIX, "1 + 1"): ("2\n", "", 0)}


def test_the_simulated_runner_gives_every_curated_answer_it_was_taught():
    runner = SimulatedRunner(curated_scripts())
    for entry in ENTRIES:
        for cell in entry.cells:
            if cell.expected is None or cell.json_output or cell.mode is not EvalMode.EVAL:
                continue
            request = RunRequest(cell.source, CellKind.NIX, cell.mode)
            result = run(runner.run(request, Limits(5.0, 10_000)))
            assert (result.stdout, result.exit_code) == (cell.expected, 0), (entry.id, cell.source)


def test_derivation_cells_need_no_script_because_the_simulation_already_answers_them():
    runner = SimulatedRunner(curated_scripts())
    for entry in ENTRIES:
        for cell in entry.cells:
            if cell.kind.runnable and cell.mode is EvalMode.INSTANTIATE:
                result = run(runner.run(RunRequest(cell.source, mode=cell.mode), Limits(5, 10_000)))
                assert result.stdout.startswith("/nix/store/") and result.stdout.endswith(".drv\n")


def test_curated_scripts_are_exactly_what_the_status_counts(curated):
    assert len(curated_scripts()) == curated.status().simulated_answers == len(curated.scripts())
    assert curated.scripts() is not curated.scripts()  # a copy: callers cannot change the table


def test_the_runner_extension_learns_extra_prepared_answers():
    api = RunnerApi(SimpleNamespace(runner_mode="simulated"), scripts=curated_scripts())
    first = ENTRIES[0]
    cell = next(c for c in first.cells if c.expected is not None and not c.json_output)
    result = run(api.service.run(RunRequest(cell.source)))
    assert result.stdout == cell.expected and result.runner == "simulated"


# -- the connector --------------------------------------------------------------------------
def test_the_module_declares_what_it_provides_and_that_everything_else_is_optional():
    spec = CatalogApi.spec
    assert spec.provides == (CatalogProtocol,) and spec.requires == ()
    assert {p.__name__ for p in spec.optional} == {
        "CatalogSettings",
        "LoggerProtocol",
        "NotebooksProtocol",
    }
    assert CatalogApi.sections == ((CatalogConfig, CatalogSettings),)
    assert {s.key for s in CatalogConfig.specs()} == {
        "catalog_default_page_size",
        "catalog_max_page_size",
        "catalog_new_notebook_tag",
        "catalog_provenance",
    }
    assert all(s.doc for s in CatalogConfig.specs())


def test_it_works_alone_and_says_that_it_cannot_inject():
    api = CatalogApi(SimpleNamespace())
    assert api.service.status().can_inject is False
    assert api.health().data["can_inject"] is False and api.health().data["entries"] == 13
    with pytest.raises(CatalogUnavailableError, match="no notebooks module"):
        run(api.service.inject(OWNER, "hashing"))


def test_custom_sources_replace_the_builtin_ones():
    api = CatalogApi(sources=[ListSource(make_entry(), name="mine")])
    assert api.service.status().sources == ("mine",) and api.service.get("sample-entry")


def test_a_notebooks_module_connected_later_enables_injecting():
    api = CatalogApi()
    service_before = api.service
    assert service_before.status().can_inject is False
    api.connect({NotebooksProtocol: object()})
    assert api.service is service_before and service_before.status().can_inject is True


# -- on the real stack ----------------------------------------------------------------------
def scenario(body, env=None):
    environ = {
        "ARCHE_LOG_CONSOLE": "false",
        "ARCHE_DB_PATH": ":memory:",
        "ARCHE_RUNNER_MODE": "simulated",
        **(env or {}),
    }
    settings_api = SettingsApi(sources=[EnvSource(environ=environ)])
    engine = standard(settings=settings_api)
    # as in the app: the catalog teaches the simulated runner its examples
    runner = RunnerApi(scripts=curated_scripts())
    engine.use(DatabaseApi()).use(runner).use(NotebooksApi()).use(CatalogApi())

    async def main():
        async with engine:
            ctx = SimpleNamespace(engine=engine, settings=settings_api.settings)
            return await body(engine.get(CatalogProtocol), engine.get(NotebooksProtocol), ctx)

    return asyncio.run(main())


def test_the_engine_starts_notebooks_before_the_catalog_and_reserves_four_settings():
    settings_api = SettingsApi(sources=[EnvSource(environ={"ARCHE_LOG_CONSOLE": "false"})])
    engine = standard(settings=settings_api)
    engine.use(DatabaseApi()).use(RunnerApi()).use(CatalogApi()).use(NotebooksApi())
    order = engine.wire().order
    assert order.index("nixstudio.notebooks") < order.index("nixstudio.catalog")
    keys = {s.key for s in settings_api.settings.specs() if s.key.startswith("catalog_")}
    assert len(keys) == 4


async def whole(notebooks, notebook_id):
    return await notebooks.get(OWNER, notebook_id)


def test_injecting_makes_a_new_notebook_with_every_cell_tags_and_provenance():
    async def body(catalog, notebooks, ctx):
        done = await catalog.inject(OWNER, "names-and-versions")
        notebook = await whole(notebooks, done.notebook_id)
        return done, notebook

    done, notebook = scenario(body)
    entry = next(e for e in ENTRIES if e.id == "names-and-versions")
    assert done.created and done.revision == 1 and done.entry == entry.id
    assert notebook.title == entry.title and notebook.revision == 1
    assert notebook.tags == tuple(sorted({*entry.tags, "catalog"}))
    assert [(c.kind, c.source) for c in notebook.cells] == [(c.kind, c.source) for c in entry.cells]
    assert [c.metadata["catalog"] for c in notebook.cells] == [
        {"entry": entry.id, "part": n} for n in range(len(entry.cells))
    ]
    assert [c.id for c in done.cells] == [c.id for c in notebook.cells]


def test_an_injected_notebook_title_and_provenance_follow_the_settings():
    async def body(catalog, notebooks, ctx):
        named = await catalog.inject(OWNER, "hashing", title="My hashes")
        plain = await catalog.inject(OWNER, "hashing")
        return await whole(notebooks, named.notebook_id), await whole(notebooks, plain.notebook_id)

    named, plain = scenario(
        body, {"ARCHE_CATALOG_PROVENANCE": "false", "ARCHE_CATALOG_NEW_NOTEBOOK_TAG": ""}
    )
    hashing = next(e for e in ENTRIES if e.id == "hashing")
    assert named.title == "My hashes" and plain.title == hashing.title
    assert all(cell.metadata == {} for cell in named.cells)
    assert "catalog" not in named.tags


def test_injected_cells_run_in_the_notebook_with_the_answers_the_catalog_taught():
    async def body(catalog, notebooks, ctx):
        done = await catalog.inject(OWNER, "names-and-versions")
        results = []
        for cell in done.cells:
            if cell.kind.runnable:
                run_ = await notebooks.run_cell(OWNER, done.notebook_id, cell.id)
                results.append((cell.source, run_.execution.stdout, run_.execution.ok))
        return results

    results = scenario(body)
    entry = next(e for e in ENTRIES if e.id == "names-and-versions")
    expected = {c.source: c.expected for c in entry.cells if c.expected is not None}
    assert results and all(ok for _, _, ok in results)
    assert all(out == expected[src] for src, out, _ in results if src in expected)


def test_adding_to_an_existing_notebook_inserts_all_cells_at_the_index_in_one_step():
    async def body(catalog, notebooks, ctx):
        mine = await notebooks.create(
            OWNER, cells=[CellDraft(CellType.NIX, "first"), CellDraft(CellType.NIX, "last")]
        )
        done = await catalog.inject(OWNER, "hashing", notebook_id=mine.id, index=1)
        return mine, done, await whole(notebooks, mine.id)

    mine, done, notebook = scenario(body)
    entry = next(e for e in ENTRIES if e.id == "hashing")
    sources = [c.source for c in notebook.cells]
    assert sources[0] == "first" and sources[-1] == "last"
    assert sources[1 : 1 + len(entry.cells)] == [c.source for c in entry.cells]
    assert done.created is False and done.notebook_id == mine.id and done.revision == 2
    assert notebook.revision == 2 and notebook.title == mine.title  # tags and title untouched


def test_adding_without_an_index_goes_to_the_end():
    async def body(catalog, notebooks, ctx):
        mine = await notebooks.create(OWNER, cells=[CellDraft(CellType.NIX, "keep")])
        await catalog.inject(OWNER, "hashing", notebook_id=mine.id)
        return await whole(notebooks, mine.id)

    notebook = scenario(body)
    assert notebook.cells[0].source == "keep" and len(notebook.cells) == 1 + 3


def test_a_stale_revision_refuses_the_whole_injection_and_changes_nothing():
    async def body(catalog, notebooks, ctx):
        mine = await notebooks.create(OWNER, cells=[CellDraft(CellType.NIX, "x")])
        await notebooks.update(OWNER, mine.id, title="moved on")  # now at revision 2
        with pytest.raises(RevisionConflictError):
            await catalog.inject(OWNER, "hashing", notebook_id=mine.id, expected_revision=1)
        ok = await catalog.inject(OWNER, "hashing", notebook_id=mine.id, expected_revision=2)
        return ok.revision, len((await whole(notebooks, mine.id)).cells)

    assert scenario(body) == (3, 4)


def test_an_injection_that_does_not_fit_adds_none_of_its_cells():
    async def body(catalog, notebooks, ctx):
        mine = await notebooks.create(OWNER, cells=[CellDraft(CellType.NIX, "a")])
        with pytest.raises(LimitExceededError, match="cells; the limit is 3"):
            await catalog.inject(OWNER, "names-and-versions", notebook_id=mine.id)
        ctx.settings.set(
            "notebooks_max_cells", 10
        )  # room for the cells: now only the index is wrong
        with pytest.raises(InvalidNotebookError, match="between 0 and 1"):
            await catalog.inject(OWNER, "hashing", notebook_id=mine.id, index=9)
        after = await whole(notebooks, mine.id)
        return after.revision, [c.source for c in after.cells]

    assert scenario(body, {"ARCHE_NOTEBOOKS_MAX_CELLS": "3"}) == (1, ["a"])


def test_options_that_do_not_go_together_are_refused():
    async def body(catalog, notebooks, ctx):
        mine = await notebooks.create(OWNER)
        with pytest.raises(InvalidCatalogRequestError, match="only apply when adding"):
            await catalog.inject(OWNER, "hashing", index=0)
        with pytest.raises(InvalidCatalogRequestError, match="only apply when adding"):
            await catalog.inject(OWNER, "hashing", expected_revision=1)
        with pytest.raises(InvalidCatalogRequestError, match="only applies to a new notebook"):
            await catalog.inject(OWNER, "hashing", notebook_id=mine.id, title="x")
        assert (await notebooks.list(OWNER)).total == 1  # nothing was made

    scenario(body)


def test_injecting_an_unknown_entry_or_into_someone_elses_notebook_fails():
    from nixstudio.notebooks import NotebookNotFoundError

    async def body(catalog, notebooks, ctx):
        theirs = await notebooks.create("alice")
        with pytest.raises(EntryNotFoundError):
            await catalog.inject(OWNER, "nope")
        with pytest.raises(NotebookNotFoundError):
            await catalog.inject(OWNER, "hashing", notebook_id=theirs.id)
        with pytest.raises(NotebookNotFoundError):
            await catalog.inject(OWNER, "hashing", notebook_id="missing")

    scenario(body)


def test_the_notebook_quota_applies_to_new_injected_notebooks():
    async def body(catalog, notebooks, ctx):
        await catalog.inject(OWNER, "hashing")
        with pytest.raises(LimitExceededError, match="1 notebooks"):
            await catalog.inject(OWNER, "hashing")
        await catalog.inject("someone-else", "hashing")  # the limit is per owner

    scenario(body, {"ARCHE_NOTEBOOKS_MAX_NOTEBOOKS": "1"})


def test_health_and_status_on_the_running_engine():
    async def body(catalog, notebooks, ctx):
        report = await ctx.engine.health()
        return report.components["nixstudio.catalog"], catalog.status()

    health, status = scenario(body)
    assert dict(health.data) == {"entries": 13, "tags": 15, "can_inject": True}
    assert status.can_inject is True and status.sources == ("builtin",)


def test_catalog_settings_are_live_and_invalid_ones_are_refused():
    async def body(catalog, notebooks, ctx):
        assert catalog.search().limit == 20
        ctx.settings.set("catalog_default_page_size", 3)
        assert catalog.search().limit == 3
        with pytest.raises(ValueError, match="catalog_max_page_size"):
            ctx.settings.set("catalog_max_page_size", 0)
        ctx.settings.set("catalog_new_notebook_tag", "course")
        done = await catalog.inject(OWNER, "hashing")
        return (await whole(notebooks, done.notebook_id)).tags

    assert "course" in scenario(body)
