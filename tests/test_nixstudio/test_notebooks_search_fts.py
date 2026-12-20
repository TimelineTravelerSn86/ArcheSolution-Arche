"""Ranked full-text search (SQLite FTS5) in the notebook store, and its fallback."""

import time

from test_notebooks_store import cell, make, nb, search, searchable

from nixstudio.notebooks import CellType
from nixstudio.notebooks import store as store_module


def found(store, query, **kw):
    return [(h.match, h.notebook_id, h.cell_id) for h in search(store, query, **kw)]


def test_the_index_is_prepared_on_first_use_and_a_search_is_indexed():
    _, store = make()
    assert store.search_engine == "unprepared"
    store.create(nb("a", title="Flake notes", cells=[cell("a1", "hello")]))
    assert store.search_engine == "fts5"


def test_search_ignores_case_and_accents_and_matches_word_beginnings():
    _, store = make()
    store.create(
        nb(
            "a",
            title="Cooking",
            cells=[
                cell("a1", "Crème brûlée needs patience", CellType.MARKDOWN),
                cell("a2", "let closure = analyse path; in closure", CellType.NIX),
            ],
        )
    )
    assert ("cell", "a", "a1") in found(store, "CREME")
    assert ("cell", "a", "a1") in found(store, "brulee patience")
    assert ("cell", "a", "a2") in found(store, "clos")  # a prefix finds the whole word
    hit = next(h for h in search(store, "creme") if h.cell_id == "a1")
    assert hit.snippet.startswith("Crème")  # the excerpt lines up with the accented original


def test_better_matches_rank_first():
    _, store = make()
    filler = [cell(f"f{i}", f"unrelated text number {i}", CellType.MARKDOWN) for i in range(6)]
    long_text = " ".join(["words"] * 60) + " closure " + " ".join(["more"] * 60)
    store.create(
        nb(
            "a",
            title="T",
            cells=[cell("long", long_text), cell("exact", "closure closure"), *filler],
        )
    )
    hits = [h.cell_id for h in search(store, "closure") if h.match == "cell"]
    assert hits[:2] == ["exact", "long"]


def test_every_word_must_match_and_nothing_a_user_types_is_query_syntax():
    store = searchable()
    assert [h.cell_id for h in search(store, "let flake")] == ["a2"]
    for hostile in [
        "AND",
        '"',
        'a" OR "b',
        "(flake",
        "NEAR(flake let)",
        "flake*",
        "'; DROP TABLE cells; --",
        "-flake",
        "col:flake",
    ]:
        search(store, hostile)  # must not raise
    assert search(store, "flake AND let") == ()  # AND is just a word here, and no cell has it
    assert search(store, "NOT zzz") == ()  # NOT is a word like any other (a prefix of "notes")


def test_punctuation_that_cannot_be_tokenised_falls_back_to_the_substring_scan():
    _, store = make()
    store.create(
        nb("a", title="T", cells=[cell("a1", "let x = 2; in x * 21"), cell("a2", "no operators")])
    )
    assert [h.cell_id for h in search(store, "x * 21")] == ["a1"]  # the scan finds it
    assert [h.cell_id for h in search(store, "=")] == ["a1"]


def test_the_index_follows_every_kind_of_change():
    store = searchable()
    store.update_header("a", title="Renamed", tags=["fresh"], metadata={}, revision=2, updated_at=9)
    assert ("title", "a", None) in found(store, "renamed") and ("title", "a", None) in found(
        store, "fresh"
    )
    assert ("title", "a", None) not in found(store, "notes")  # the old title is gone
    store.save_cell("a", cell("a2", "totally different", CellType.NIX))
    assert found(store, "different") == [("cell", "a", "a2")] and "a2" not in [
        c for _, _, c in found(store, "let")
    ]
    store.insert_cell("a", cell("a4", "freshword"))
    assert found(store, "freshword") == [("cell", "a", "a4")]
    store.delete_cell("a", "a3")
    assert found(store, "check") == []
    assert store.delete("demo", "a") and ("cell", "a", "a1") not in found(store, "flake")
    assert found(store, "flake") == [("cell", "b", "b1")]


def test_deleting_everything_of_one_owner_leaves_the_others_searchable():
    store = searchable()
    assert store.delete_all("demo") == 2
    assert search(store, "flake") == ()
    assert [
        h.notebook_id for h in store.search("other", "flake", tag=None, kind=None, limit=9)
    ] == ["x", "x"]


def test_the_incrementally_kept_index_equals_one_rebuilt_from_scratch():
    store = searchable()
    store.update_header(
        "a", title="Changed title", tags=["t"], metadata={}, revision=2, updated_at=5
    )
    store.save_cell("b", cell("b1", "flake changed", CellType.NIX))
    store.insert_cell("b", cell("b2", "another flake"))
    store.delete_cell("a", "a1")
    before = {q: found(store, q) for q in ("flake", "changed", "another", "title", "let", "check")}
    store.rebuild_search_index()
    assert {q: found(store, q) for q in before} == before


def test_notebooks_written_before_the_index_existed_are_found_after_the_first_search():
    database, store = make()
    with database.transaction() as conn:  # written by something that knows nothing of the index
        conn.execute(
            "INSERT INTO notebooks (id, owner, title, created_at, updated_at) VALUES ('n', 'demo', 'Legacy flake', 1, 1)"
        )
        conn.execute(
            "INSERT INTO cells (notebook_id, id, position, kind, source) VALUES ('n', 'c', 0, 'nix', 'legacy source')"
        )
    assert store.search_engine == "unprepared"
    assert found(store, "legacy") == [("title", "n", None), ("cell", "n", "c")]
    assert store.search_engine == "fts5"


def test_filters_work_on_the_indexed_path_too():
    store = searchable()
    assert found(store, "flake", kind="bash") == [("cell", "a", "a3")]
    assert {nid for _, nid, _ in found(store, "flake", tag="nix")} == {"a"}
    assert len(search(store, "flake", limit=2)) == 2


def test_a_sqlite_without_fts5_degrades_to_the_scan_instead_of_failing(monkeypatch):
    monkeypatch.setattr(
        store_module, "_INDEX_DDL", ("CREATE VIRTUAL TABLE bad USING no_such_module(a)",)
    )
    _, store = make()
    store.create(nb("a", title="Flake notes", cells=[cell("a1", "hello flake")]))
    assert store.search_engine == "scan"
    assert found(store, "lake") == [
        ("title", "a", None),
        ("cell", "a", "a1"),
    ]  # a substring: only a scan does this


def test_the_scan_fallback_keeps_the_old_ordering():
    store = searchable()
    store._fts = False
    assert found(store, "flake") == [
        ("title", "a", None),
        ("cell", "a", "a1"),
        ("cell", "a", "a2"),
        ("cell", "a", "a3"),
        ("cell", "b", "b1"),
    ]


def test_search_stays_fast_on_thousands_of_notebooks():
    _, store = make()
    for i in range(1500):
        store.create(
            nb(
                f"n{i}",
                title=f"Notebook {i}",
                cells=[
                    cell(f"c{i}a", f"let value{i} = {i}; in value{i}"),
                    cell(f"c{i}b", "some words about nix flakes and closures"),
                ],
            )
        )
    store.create(nb("target", title="Special", cells=[cell("t", "needle in a haystack")]))
    began = time.perf_counter()
    assert found(store, "needle") == [("cell", "target", "t")]
    assert time.perf_counter() - began < 0.5
