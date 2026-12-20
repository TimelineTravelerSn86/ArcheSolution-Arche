"""The sqlite store, straight on a database (no service, no engine)."""

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from arche.ext.database import DatabaseConfig, DatabaseService
from nixstudio.notebooks import (
    MIGRATIONS,
    MODULE,
    Cell,
    CellType,
    LastRun,
    Notebook,
    NotebookStore,
    Output,
    SqliteNotebookStore,
)
from nixstudio.notebooks.models import LIST_ORDERS
from nixstudio.notebooks.store import ORDERS, like_pattern, snippet_for
from nixstudio.runner import EvalMode

RUN = LastRun("simulated", "nix-instantiate", 0, 1.5, False, False, 100.0)


def make(**settings):
    database = DatabaseService(DatabaseConfig(SimpleNamespace(db_path=":memory:", **settings)))
    database.open()
    database.register_migrations(MODULE, MIGRATIONS)
    database.migrate()
    return database, SqliteNotebookStore(database)


def nb(id="n1", owner="demo", title="Title", cells=(), tags=(), created=1.0, updated=1.0, **kw):
    return Notebook(
        id=id,
        owner=owner,
        title=title,
        cells=tuple(cells),
        tags=tuple(tags),
        metadata=kw.pop("metadata", {}),
        revision=kw.pop("revision", 1),
        execution_counter=kw.pop("execution_counter", 0),
        created_at=created,
        updated_at=updated,
    )


def cell(id="c1", source="1", kind=CellType.NIX, **kw):
    return Cell(id, kind, source, **kw)


def test_the_store_satisfies_its_protocol_and_the_order_names_agree():
    _, store = make()
    assert isinstance(store, NotebookStore)
    assert set(ORDERS) == set(LIST_ORDERS)


# -- create and load ----------------------------------------------------------------------
def test_everything_about_a_notebook_survives_a_round_trip():
    _, store = make()
    full = cell(
        "c1",
        "let a = 1; in a",
        mode=EvalMode.INSTANTIATE,
        json_output=True,
        execution_count=4,
        outputs=(Output("stdout", "ünï\n"), Output("stderr", "w")),
        last_run=RUN,
        metadata={"collapsed": True, "n": [1, 2]},
    )
    original = nb(
        title="Ünïcode ❄",
        cells=[cell("m", "# hi", CellType.MARKDOWN), full, cell("b", "ls", CellType.BASH)],
        tags=["b", "a"],
        metadata={"k": {"x": 1}},
        revision=3,
        execution_counter=4,
        created=5.0,
        updated=9.0,
    )
    store.create(original)
    loaded = store.load("demo", "n1")
    assert loaded == replace(original, tags=("a", "b"))  # tags come back sorted
    assert [c.id for c in loaded.cells] == ["m", "c1", "b"]


def test_a_notebook_of_another_owner_does_not_exist():
    _, store = make()
    store.create(nb(owner="alice"))
    assert store.load("bob", "n1") is None and store.header("bob", "n1") is None
    assert store.load("alice", "n1") is not None


def test_a_failed_create_leaves_nothing_behind():
    _, store = make()
    with pytest.raises(Exception):  # the second cell repeats an id  # noqa: B017
        store.create(nb(cells=[cell("same"), cell("same")]))
    assert store.load("demo", "n1") is None and store.stats().notebooks == 0


def test_the_header_counts_cells_and_carries_the_counter():
    _, store = make()
    store.create(nb(cells=[cell("a"), cell("b")], tags=["x"], execution_counter=7, revision=2))
    header = store.header("demo", "n1")
    assert (header.cell_count, header.tags, header.execution_counter, header.revision) == (
        2,
        ("x",),
        7,
        2,
    )
    assert header.summary().cell_count == 2


# -- listing ------------------------------------------------------------------------------
def seeded():
    database, store = make()
    store.create(nb("a", title="Alpha flakes", tags=["nix", "flakes"], created=3, updated=10))
    store.create(
        nb("b", title="beta basics", tags=["nix"], created=2, updated=30, cells=[cell("c")])
    )
    store.create(nb("c", title="Gamma", tags=[], created=1, updated=20))
    store.create(nb("z", owner="other", title="Alpha elsewhere", tags=["nix"]))
    return database, store


def titles(result):
    return [s.title for s in result[0]]


def page(store, **kw):
    args = {"tag": None, "query": None, "order": "updated", "limit": 50, "offset": 0, **kw}
    return store.page("demo", **args)


def test_listing_orders_by_recent_creation_or_title_and_counts_only_this_owner():
    _, store = seeded()
    assert titles(page(store)) == ["beta basics", "Gamma", "Alpha flakes"]
    assert titles(page(store, order="created")) == ["Alpha flakes", "beta basics", "Gamma"]
    assert titles(page(store, order="title")) == ["Alpha flakes", "beta basics", "Gamma"]
    assert page(store)[1] == 3


def test_a_summary_shows_cell_count_tags_and_revision():
    _, store = seeded()
    beta = next(s for s in page(store)[0] if s.id == "b")
    assert (beta.cell_count, beta.tags, beta.revision) == (1, ("nix",), 1)


def test_listing_filters_by_tag_and_by_title_words():
    _, store = seeded()
    assert titles(page(store, tag="flakes")) == ["Alpha flakes"]
    assert sorted(titles(page(store, tag="nix"))) == ["Alpha flakes", "beta basics"]
    assert titles(page(store, query="ALPHA")) == ["Alpha flakes"]  # ASCII is case-insensitive
    assert titles(page(store, query="a b")) == ["beta basics"]  # every word must match
    assert page(store, tag="nope") == ((), 0)


def test_like_wildcards_in_a_query_are_taken_literally():
    _, store = make()
    store.create(nb("a", title="100% sure"))
    store.create(nb("b", title="a_b"))
    store.create(nb("c", title="other"))
    assert titles(page(store, query="%")) == ["100% sure"]
    assert titles(page(store, query="_")) == ["a_b"]
    assert like_pattern("a%b_c\\") == "%a\\%b\\_c\\\\%"


def test_paging_slices_and_still_reports_the_total():
    _, store = seeded()
    first, total = page(store, limit=2, offset=0)
    rest, _ = page(store, limit=2, offset=2)
    assert total == 3 and len(first) == 2 and len(rest) == 1
    assert [s.title for s in (*first, *rest)] == ["beta basics", "Gamma", "Alpha flakes"]
    assert page(store, limit=2, offset=99)[0] == ()


def test_an_unknown_order_is_refused_before_any_sql_runs():
    _, store = seeded()
    with pytest.raises(ValueError, match="order"):
        page(store, order="title; DROP TABLE notebooks")


def test_listing_many_notebooks_loads_tags_in_one_go_and_keeps_them_apart():
    _, store = make()
    for index in range(30):
        store.create(nb(f"n{index:02}", title=f"nb {index}", tags=[f"t{index % 3}"], updated=index))
    items, total = page(store, limit=30)
    assert total == 30 and all(len(s.tags) == 1 for s in items)
    assert {s.id: s.tags for s in items}["n04"] == ("t1",)


# -- deleting -----------------------------------------------------------------------------
def test_deleting_removes_cells_and_tags_too_and_only_for_the_owner():
    database, store = seeded()
    assert store.delete("other", "b") is False  # not theirs...
    with database.read() as conn:  # ...and nothing of it was touched
        assert conn.execute("SELECT COUNT(*) FROM cells WHERE notebook_id = 'b'").fetchone()[0] == 1
        assert (
            conn.execute("SELECT COUNT(*) FROM notebook_tags WHERE notebook_id = 'b'").fetchone()[0]
            == 1
        )
    assert store.load("demo", "b") is not None
    assert store.delete("demo", "b") is True
    assert store.delete("demo", "b") is False
    with database.read() as conn:
        assert conn.execute("SELECT COUNT(*) FROM cells WHERE notebook_id = 'b'").fetchone()[0] == 0
        assert (
            conn.execute("SELECT COUNT(*) FROM notebook_tags WHERE notebook_id = 'b'").fetchone()[0]
            == 0
        )


def test_deleting_leaves_no_orphans_even_with_foreign_keys_off():
    database, store = make(db_foreign_keys=False)
    store.create(nb(cells=[cell("a")], tags=["x"]))
    store.delete("demo", "n1")
    with database.read() as conn:
        assert conn.execute("SELECT COUNT(*) FROM cells").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM notebook_tags").fetchone()[0] == 0


def test_a_store_count_is_per_owner():
    _, store = seeded()
    assert store.count("demo") == 3 and store.count("other") == 1 and store.count("nobody") == 0


# -- editing the header -------------------------------------------------------------------
def test_updating_the_header_replaces_title_tags_and_metadata():
    _, store = seeded()
    store.update_header(
        "a", title="New", tags=["x", "y"], metadata={"m": 1}, revision=5, updated_at=99.0
    )
    header = store.header("demo", "a")
    assert (header.title, header.tags, header.metadata, header.revision, header.updated_at) == (
        "New",
        ("x", "y"),
        {"m": 1},
        5,
        99.0,
    )


def test_touch_changes_only_revision_and_time():
    _, store = seeded()
    store.touch("a", revision=9, updated_at=50.0)
    header = store.header("demo", "a")
    assert (header.revision, header.updated_at, header.title) == (9, 50.0, "Alpha flakes")


# -- cells --------------------------------------------------------------------------------
def test_cells_can_be_inserted_ordered_saved_and_deleted():
    _, store = make()
    store.create(nb(cells=[cell("a"), cell("b")]))
    store.insert_cell("n1", cell("c", "3"))
    assert store.cell_ids("n1") == ("a", "b", "c")
    store.set_order("n1", ["c", "a", "b"])
    assert store.cell_ids("n1") == ("c", "a", "b")
    assert [c.id for c in store.load("demo", "n1").cells] == ["c", "a", "b"]
    assert store.save_cell("n1", replace(store.get_cell("n1", "a"), source="changed")) is True
    assert store.get_cell("n1", "a").source == "changed"
    assert store.save_cell("n1", cell("ghost")) is False
    assert store.delete_cell("n1", "b") is True and store.delete_cell("n1", "b") is False
    assert store.get_cell("n1", "b") is None


def test_cell_ids_only_need_to_be_unique_inside_one_notebook():
    _, store = make()
    store.create(nb("one", cells=[cell("a", "from one")]))
    store.create(nb("two", cells=[cell("a", "from two")]))
    assert store.get_cell("one", "a").source == "from one"
    assert store.get_cell("two", "a").source == "from two"


def test_content_bytes_counts_utf8_bytes_not_characters():
    _, store = make()
    store.create(nb(cells=[cell("a", "éé"), cell("b", "abc")]))
    assert store.content_bytes("n1") == 4 + 3
    assert store.content_bytes("missing") == 0


# -- running ------------------------------------------------------------------------------
def test_a_run_is_saved_with_the_next_execution_number():
    _, store = make()
    store.create(nb(cells=[cell("a", "code"), cell("b", "other")], execution_counter=5))
    saved = store.record_run(
        "n1", "a", expected_source="code", outputs=[Output("stdout", "ok")], last_run=RUN
    )
    assert (saved.execution_count, saved.outputs, saved.last_run) == (
        6,
        (Output("stdout", "ok"),),
        RUN,
    )
    again = store.record_run("n1", "b", expected_source="other", outputs=[], last_run=RUN)
    assert again.execution_count == 7
    assert store.header("demo", "n1").execution_counter == 7
    assert store.header("demo", "n1").updated_at == RUN.ran_at


def test_a_run_is_not_saved_if_the_cell_changed_or_vanished_meanwhile():
    _, store = make()
    store.create(nb(cells=[cell("a", "new code")], execution_counter=2))
    assert store.record_run("n1", "a", expected_source="old code", outputs=[], last_run=RUN) is None
    assert store.record_run("n1", "gone", expected_source="x", outputs=[], last_run=RUN) is None
    assert (
        store.record_run("nope", "a", expected_source="new code", outputs=[], last_run=RUN) is None
    )
    assert store.header("demo", "n1").execution_counter == 2  # no number was spent
    assert store.get_cell("n1", "a").execution_count is None


def test_a_saved_run_does_not_touch_the_revision():
    _, store = make()
    store.create(nb(cells=[cell("a")], revision=3))
    store.record_run("n1", "a", expected_source="1", outputs=[], last_run=RUN)
    assert store.header("demo", "n1").revision == 3


def test_outputs_can_be_cleared_for_one_cell_or_all():
    _, store = make()
    ran = dict(execution_count=1, outputs=(Output("stdout", "x"),), last_run=RUN)
    store.create(nb(cells=[cell("a", **ran), cell("b", **ran)]))
    assert store.clear_outputs("n1", "a", updated_at=7.0) == 1
    a, b = store.get_cell("n1", "a"), store.get_cell("n1", "b")
    assert (a.outputs, a.last_run, a.execution_count) == ((), None, None) and b.outputs
    assert store.clear_outputs("n1", None, updated_at=8.0) == 1  # only "b" still had output
    assert store.clear_outputs("n1", "nope", updated_at=9.0) == 0
    assert store.header("demo", "n1").updated_at == 8.0  # a no-op clear does not touch the time


def test_clearing_when_nothing_is_saved_counts_nothing_and_changes_nothing():
    _, store = make()
    store.create(nb(cells=[cell("a"), cell("b")], updated=5.0))
    assert store.clear_outputs("n1", None, updated_at=99.0) == 0
    assert store.clear_outputs("n1", "a", updated_at=99.0) == 0
    assert store.header("demo", "n1").updated_at == 5.0


def test_a_cell_with_only_an_execution_number_or_only_telemetry_still_counts_as_having_a_run():
    _, store = make()
    store.create(nb(cells=[cell("a", execution_count=3), cell("b", last_run=RUN), cell("c")]))
    assert store.clear_outputs("n1", None, updated_at=9.0) == 2
    assert (
        store.get_cell("n1", "a").execution_count is None
        and store.get_cell("n1", "b").last_run is None
    )


# -- tags ---------------------------------------------------------------------------------
def test_tags_are_counted_per_owner_most_used_first():
    _, store = seeded()
    assert [(t.tag, t.count) for t in store.tags("demo")] == [("nix", 2), ("flakes", 1)]
    assert [(t.tag, t.count) for t in store.tags("other")] == [("nix", 1)]
    assert store.tags("nobody") == ()


# -- search -------------------------------------------------------------------------------
def searchable():
    _, store = make()
    store.create(
        nb(
            "a",
            title="Flake notes",
            tags=["nix"],
            updated=3,
            cells=[
                cell("a1", "# Intro\nflakes are great", CellType.MARKDOWN),
                cell("a2", "let flake = 1;\nin flake", CellType.NIX),
                cell("a3", "nix flake check", CellType.BASH),
            ],
        )
    )
    store.create(
        nb("b", title="Other", tags=["misc"], updated=2, cells=[cell("b1", "flake = {};")])
    )
    store.create(nb("x", owner="other", title="Flake of someone else", cells=[cell("x1", "flake")]))
    return store


def search(store, query="", **kw):
    return store.search("demo", query, **{"tag": None, "kind": None, "limit": 50, **kw})


def test_search_finds_titles_and_cells_across_notebooks_but_not_other_owners():
    hits = search(searchable(), "flake")
    assert hits[0].match == "title"  # a title is a better answer than a mention in a cell
    assert {(h.match, h.notebook_id, h.cell_id) for h in hits} == {
        ("title", "a", None),
        ("cell", "a", "a1"),
        ("cell", "a", "a2"),
        ("cell", "a", "a3"),
        ("cell", "b", "b1"),
    }


def test_every_word_must_match_in_the_same_cell():
    hits = search(searchable(), "let flake")
    assert [h.cell_id for h in hits] == ["a2"]
    assert search(searchable(), "let nonsense") == ()


def test_a_cell_hit_says_where_it_is_and_what_it_looks_like():
    hit = next(h for h in search(searchable(), "let flake") if h.cell_id == "a2")
    assert (hit.cell_index, hit.kind, hit.line, hit.notebook_title) == (
        1,
        CellType.NIX,
        1,
        "Flake notes",
    )
    assert hit.snippet == "let flake = 1; in flake"
    (late,) = search(searchable(), "great")  # the match is on the second line of the cell
    assert (late.cell_id, late.line, late.kind) == ("a1", 2, CellType.MARKDOWN)


def test_search_can_be_limited_to_one_kind_of_cell_which_skips_titles():
    hits = search(searchable(), "flake", kind="bash")
    assert [(h.match, h.cell_id) for h in hits] == [("cell", "a3")]


def test_search_can_be_limited_to_notebooks_with_a_tag():
    hits = search(searchable(), "flake", tag="nix")
    assert {h.notebook_id for h in hits} == {"a"}


def test_a_tag_alone_lists_the_notebooks_that_carry_it():
    hits = search(searchable(), "", tag="misc")
    assert [(h.match, h.notebook_id, h.cell_id) for h in hits] == [("tag", "b", None)]


def test_search_respects_the_limit_and_fills_it_with_titles_first():
    hits = search(searchable(), "flake", limit=2)
    assert [h.match for h in hits] == ["title", "cell"]


def test_search_treats_wildcards_literally():
    store = searchable()
    assert search(store, "%") == () and search(store, "_") == ()
    store.insert_cell("a", cell("a4", "100% done"))
    assert [h.cell_id for h in search(store, "100%")] == ["a4"]


def test_snippets_are_short_one_line_and_marked_where_cut():
    line, text = snippet_for("x" * 200 + " needle " + "y" * 200, ["needle"])
    assert (
        line == 1
        and text.startswith("…")
        and text.endswith("…")
        and "needle" in text
        and len(text) < 150
    )
    line, text = snippet_for("one\ntwo\n\n  three  needle", ["needle"])
    assert line == 4 and "\n" not in text and text == "one two three needle"
    assert snippet_for("abc", ["zzz"]) == (1, "abc")  # no word found: the start of the cell


# -- stats --------------------------------------------------------------------------------
def test_stats_count_everything_across_owners():
    _, store = seeded()
    assert (store.stats().notebooks, store.stats().cells) == (4, 1)


def test_json_stored_in_the_database_is_plain_text_other_tools_can_read():
    database, store = make()
    store.create(nb(cells=[cell("a", outputs=(Output("stdout", "é"),), last_run=RUN)]))
    with database.read() as conn:
        row = conn.execute("SELECT outputs, last_run FROM cells").fetchone()
    assert json.loads(row["outputs"]) == [{"stream": "stdout", "text": "é"}]
    assert json.loads(row["last_run"])["runner"] == "simulated" and "ok" not in json.loads(
        row["last_run"]
    )


def test_deleting_everything_of_one_owner_leaves_the_others_and_no_orphans():
    database, store = seeded()
    assert store.delete_all("demo") == 3 and store.delete_all("demo") == 0
    assert (
        store.count("demo") == 0
        and store.count("other") == 1
        and store.load("other", "z") is not None
    )
    with database.read() as conn:
        assert conn.execute("SELECT COUNT(*) FROM cells").fetchone()[0] == 0
        assert [r[0] for r in conn.execute("SELECT notebook_id FROM notebook_tags")] == ["z"]


def test_deleting_everything_of_one_owner_leaves_no_orphans_even_with_foreign_keys_off():
    database, store = make(db_foreign_keys=False)
    store.create(nb("a", cells=[cell("c1"), cell("c2")], tags=["t"]))
    store.create(nb("b", owner="other", cells=[cell("c3")], tags=["t"]))
    assert store.delete_all("demo") == 1
    with database.read() as conn:
        assert conn.execute("SELECT COUNT(*) FROM cells").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM notebook_tags").fetchone()[0] == 1
