"""The row codec: cell parts <-> the JSON kept in database columns."""

import json
from types import SimpleNamespace

from arche.ext.database import DatabaseConfig, DatabaseService
from nixstudio.notebooks import (
    MIGRATIONS,
    MODULE,
    Cell,
    CellType,
    JsonRowCodec,
    LastRun,
    Notebook,
    Output,
    RowCodec,
    SqliteNotebookStore,
)

RUN = LastRun("subprocess", "nix-instantiate --eval", 0, 12.5, False, True, 1700000000.5)


def test_the_json_codec_satisfies_the_codec_port():
    assert isinstance(JsonRowCodec(), RowCodec)


def test_outputs_round_trip_with_unicode_kept_readable():
    codec = JsonRowCodec()
    outputs = (Output("stdout", "héllo ❄\n"), Output("stderr", 'quote " and \\ backslash'))
    text = codec.dump_outputs(outputs)
    assert codec.load_outputs(text) == outputs
    assert "héllo ❄" in text  # not \\u-escaped: the database stays readable
    assert text.startswith('[{"stream":"stdout"')  # compact, other tools can read it


def test_last_run_round_trips_and_the_derived_ok_flag_is_not_stored():
    codec = JsonRowCodec()
    text = codec.dump_last_run(RUN)
    assert "ok" not in json.loads(text) and codec.load_last_run(text) == RUN
    assert codec.dump_last_run(None) is None and codec.load_last_run(None) is None


def test_metadata_round_trips():
    codec = JsonRowCodec()
    metadata = {"collapsed": True, "n": [1, 2, {"deep": None}], "é": "ü"}
    assert codec.load_metadata(codec.dump_metadata(metadata)) == metadata
    assert codec.dump_metadata({}) == "{}"


def test_damaged_columns_read_as_empty_instead_of_failing():
    codec = JsonRowCodec()
    for bad in (None, "", "not json", "{", "[1, 2", "nul\x00l"):
        assert codec.load_outputs(bad) == ()
        assert codec.load_last_run(bad) is None
        assert codec.load_metadata(bad) == {}


def test_values_of_the_wrong_shape_read_as_empty():
    codec = JsonRowCodec()
    assert codec.load_outputs('{"stream": "stdout"}') == ()  # an object, not a list
    assert codec.load_outputs('[1, "x", null, {"stream": 5, "text": "x"}]') == ()
    assert codec.load_outputs('[{"stream": "stdout", "text": "kept"}, 7]') == (
        Output("stdout", "kept"),
    )
    assert codec.load_last_run("[1]") is None
    assert codec.load_last_run('{"runner": "x"}') is None  # fields missing
    assert codec.load_last_run(json.dumps({**RUN.to_dict(), "surprise": 1})) is None
    assert codec.load_metadata("[1, 2]") == {} and codec.load_metadata('"text"') == {}


# -- through the store --------------------------------------------------------------------
def make_store(codec=None):
    database = DatabaseService(DatabaseConfig(SimpleNamespace(db_path=":memory:")))
    database.open()
    database.register_migrations(MODULE, MIGRATIONS)
    database.migrate()
    return database, SqliteNotebookStore(database, codec)


def notebook(*cells):
    return Notebook("n", "demo", "T", tuple(cells), (), {"nb": 1}, 1, 0, 1.0, 1.0)


class Marking:
    """A codec that tags what it writes, to prove the store goes through it for every part."""

    def __init__(self):
        self.inner, self.calls = JsonRowCodec(), []

    def __getattr__(self, name):
        method = getattr(self.inner, name)

        def call(*args):
            self.calls.append(name)
            return method(*args)

        return call


def test_the_store_writes_and_reads_every_part_through_its_codec():
    codec = Marking()
    _, store = make_store(codec)
    cell = Cell(
        "c",
        CellType.NIX,
        "1",
        outputs=(Output("stdout", "x"),),
        last_run=RUN,
        execution_count=1,
        metadata={"a": 1},
    )
    store.create(notebook(cell))
    assert store.load("demo", "n") == notebook(cell)
    assert {
        "dump_outputs",
        "dump_last_run",
        "dump_metadata",
        "load_outputs",
        "load_last_run",
        "load_metadata",
    } <= set(codec.calls)


def test_a_notebook_whose_stored_json_was_damaged_still_opens():
    database, store = make_store()
    store.create(
        notebook(Cell("c", CellType.NIX, "1", outputs=(Output("stdout", "x"),), last_run=RUN))
    )
    with database.transaction() as conn:
        conn.execute("UPDATE cells SET outputs = 'garbage', last_run = '{', metadata = '[]'")
        conn.execute("UPDATE notebooks SET metadata = 'garbage'")
    loaded = store.load("demo", "n")
    cell = loaded.cells[0]
    assert (cell.source, cell.outputs, cell.last_run, cell.metadata) == ("1", (), None, {})
    assert loaded.metadata == {} and store.header("demo", "n").metadata == {}


def test_what_the_store_keeps_is_readable_by_a_plain_json_parser():
    database, store = make_store()
    store.create(
        notebook(
            Cell(
                "c",
                CellType.NIX,
                "1",
                outputs=(Output("stdout", "é"),),
                last_run=RUN,
                metadata={"k": "v"},
            )
        )
    )
    with database.read() as conn:
        row = conn.execute("SELECT outputs, last_run, metadata FROM cells").fetchone()
    assert json.loads(row["outputs"]) == [{"stream": "stdout", "text": "é"}]
    assert json.loads(row["last_run"])["duration_ms"] == 12.5
    assert json.loads(row["metadata"]) == {"k": "v"}
