"""Import and export formats: round trips, foreign input, and malformed files."""

import json
from dataclasses import replace

import pytest

from nixstudio.notebooks import (
    Cell,
    CellType,
    ImportFormatError,
    IpynbFormat,
    LastRun,
    NativeFormat,
    NixFileFormat,
    Notebook,
    Output,
    builtin_formats,
)
from nixstudio.runner import EvalMode

RUN = LastRun("subprocess", "nix-instantiate --eval", 0, 12.5, False, False, 1700000000.0)


def notebook(cells=None, **changes):
    cells = (
        cells
        if cells is not None
        else (
            Cell("md1", CellType.MARKDOWN, "# Title\n\nsome *text*"),
            Cell(
                "n1",
                CellType.NIX,
                "let x = 2;\nin x * 21",
                json_output=True,
                execution_count=3,
                outputs=(Output("stdout", "42\n"), Output("stderr", "warning\n")),
                last_run=RUN,
                metadata={"collapsed": True},
            ),
            Cell("n2", CellType.NIX, "derivation {}", mode=EvalMode.INSTANTIATE),
            Cell("b1", CellType.BASH, "echo hi\nls"),
        )
    )
    base = Notebook(
        id="nb",
        owner="demo",
        title="Learning let",
        cells=tuple(cells),
        tags=("basics", "nix"),
        metadata={"custom": {"a": 1}},
        revision=4,
        execution_counter=3,
        created_at=1.0,
        updated_at=2.0,
    )
    return replace(base, **changes)


def strip(cells, *fields):
    """Cells as comparable tuples of the chosen fields."""
    return [tuple(getattr(c, f) for f in fields) for c in cells]


# -- the catalogue ------------------------------------------------------------------------
def test_the_builtin_formats_have_distinct_names_and_extensions_and_say_what_they_are():
    formats = builtin_formats()
    assert [f.name for f in formats] == ["ipynb", "json", "nix"]
    assert len({f.extension for f in formats}) == 3
    assert all(f.description and f.media_type for f in formats)


# -- native JSON: lossless ----------------------------------------------------------------
def test_native_json_round_trips_everything_but_ownership_and_dates():
    fmt = NativeFormat()
    original = notebook()
    draft = fmt.loads(fmt.dumps(original))
    assert (draft.title, draft.tags, draft.metadata) == (
        "Learning let",
        ("basics", "nix"),
        {"custom": {"a": 1}},
    )
    fields = (
        "id",
        "kind",
        "source",
        "mode",
        "json_output",
        "execution_count",
        "outputs",
        "last_run",
        "metadata",
    )
    assert strip(draft.cells, *fields) == strip(original.cells, *fields)


def test_native_json_is_recognised_by_its_marker_only():
    fmt = NativeFormat()
    assert fmt.sniff(fmt.dumps(notebook())) and not fmt.sniff("{}") and not fmt.sniff("not json")
    assert not fmt.sniff("[1, 2]") and not fmt.sniff("")
    assert not fmt.sniff(IpynbFormat().dumps(notebook()))


NATIVE_HEAD = '{"format": "nixstudio.notebook", "version": 1, '


@pytest.mark.parametrize(
    "text,message",
    [
        ("nope", "not valid JSON"),
        ("[]", "marker"),
        ('{"format": "other"}', "marker"),
        ('{"format": "nixstudio.notebook", "version": 99, "cells": []}', "version"),
        ('{"format": "nixstudio.notebook", "version": 1, "cells": "x"}', "'cells'"),
        ('{"format": "nixstudio.notebook", "version": 1, "cells": [1]}', "cell 0"),
        (NATIVE_HEAD + '"cells": [{"kind": "python"}]}', "unknown cell kind"),
        (NATIVE_HEAD + '"cells": [{"kind": "nix", "source": 5}]}', "source"),
        ('{"format": "nixstudio.notebook", "version": 1, "cells": [], "tags": "x"}', "'tags'"),
    ],
)
def test_native_json_refuses_malformed_files_with_a_clear_message(text, message):
    with pytest.raises(ImportFormatError, match=message):
        NativeFormat().loads(text)


def test_malformed_run_details_are_dropped_rather_than_failing_the_import():
    text = json.dumps(
        {
            "format": "nixstudio.notebook",
            "version": 1,
            "cells": [
                {
                    "kind": "nix",
                    "source": "1",
                    "outputs": [
                        {"stream": "bogus", "text": "x"},
                        {"stream": "stdout", "text": "ok"},
                    ],
                    "last_run": {"nothing": "useful"},
                    "execution_count": -4,
                }
            ],
        }
    )
    cell = NativeFormat().loads(text).cells[0]
    assert (
        cell.outputs == (Output("stdout", "ok"),)
        and cell.last_run is None
        and cell.execution_count is None
    )


# -- ipynb --------------------------------------------------------------------------------
def test_ipynb_output_is_valid_nbformat_4_5():
    document = json.loads(IpynbFormat().dumps(notebook()))
    assert (document["nbformat"], document["nbformat_minor"]) == (4, 5)
    assert document["metadata"]["kernelspec"]["language"] == "nix"
    md, nix, inst, bash = document["cells"]
    assert md["cell_type"] == "markdown" and "outputs" not in md
    assert nix["cell_type"] == "code" and nix["id"] == "n1" and nix["execution_count"] == 3
    assert nix["source"] == ["let x = 2;\n", "in x * 21"]  # lines, newlines kept, as Jupyter writes
    assert nix["outputs"][0] == {"output_type": "stream", "name": "stdout", "text": ["42\n"]}
    assert nix["metadata"]["nixstudio"]["kind"] == "nix" and nix["metadata"]["collapsed"] is True
    assert inst["metadata"]["nixstudio"]["mode"] == "instantiate"
    assert bash["metadata"]["nixstudio"]["kind"] == "bash"
    assert all(re.fullmatch(r"[A-Za-z0-9_-]{1,64}", c["id"]) for c in document["cells"])


import re  # noqa: E402


def test_ipynb_round_trips_cells_outputs_telemetry_title_and_tags():
    fmt = IpynbFormat()
    original = notebook()
    draft = fmt.loads(fmt.dumps(original))
    assert (draft.title, draft.tags, draft.warnings) == ("Learning let", ("basics", "nix"), ())
    assert draft.metadata["custom"] == {"a": 1} and "nixstudio" not in draft.metadata
    fields = (
        "id",
        "kind",
        "source",
        "mode",
        "json_output",
        "execution_count",
        "outputs",
        "last_run",
        "metadata",
    )
    assert strip(draft.cells, *fields) == strip(original.cells, *fields)


def test_an_empty_notebook_round_trips():
    fmt = IpynbFormat()
    draft = fmt.loads(fmt.dumps(notebook(cells=())))
    assert draft.cells == ()


def ipynb(cells, language="nix", **metadata):
    kernelspec = {"name": language, "language": language}
    return json.dumps(
        {
            "nbformat": 4,
            "nbformat_minor": 5,
            "cells": cells,
            "metadata": {"kernelspec": kernelspec, **metadata},
        }
    )


def code(source, **extra):
    return {
        "cell_type": "code",
        "metadata": {},
        "source": source,
        "outputs": [],
        "execution_count": None,
        **extra,
    }


def test_cells_without_ids_from_older_notebooks_are_accepted():
    draft = IpynbFormat().loads(ipynb([code("1 + 1")]))
    assert draft.cells[0].id is None and draft.cells[0].kind is CellType.NIX


def test_the_kernel_language_decides_for_cells_that_say_nothing():
    bash = IpynbFormat().loads(ipynb([code("echo hi")], language="bash"))
    assert bash.cells[0].kind is CellType.BASH
    sh = IpynbFormat().loads(ipynb([code("echo hi")], language="sh"))
    assert sh.cells[0].kind is CellType.BASH


def test_a_notebook_with_no_kernel_information_is_taken_as_nix():
    text = json.dumps({"nbformat": 4, "cells": [code("1")], "metadata": {}})
    assert IpynbFormat().loads(text).cells[0].kind is CellType.NIX


@pytest.mark.parametrize(
    "first_line,kind", [("%%bash", CellType.BASH), ("%%sh", CellType.BASH), ("%%nix", CellType.NIX)]
)
def test_a_cell_magic_picks_the_kind_and_is_removed_from_the_source(first_line, kind):
    draft = IpynbFormat().loads(ipynb([code([first_line + "\n", "echo hi"])], language="python"))
    cell = draft.cells[0]
    assert cell.kind is kind and cell.source == "echo hi" and draft.warnings == ()


def test_code_in_another_language_is_kept_as_a_fenced_block_with_a_warning():
    draft = IpynbFormat().loads(ipynb([code("print(1)\n"), code("x = 2")], language="python"))
    assert [c.kind for c in draft.cells] == [CellType.MARKDOWN] * 2
    assert draft.cells[0].source == "```python\nprint(1)\n```"
    assert draft.warnings == ("2 python code cell(s) were kept as markdown code blocks",)


def test_the_cells_own_metadata_beats_the_notebooks_language():
    cell = code("echo", metadata={"nixstudio": {"kind": "bash"}})
    draft = IpynbFormat().loads(ipynb([cell], language="python"))
    assert draft.cells[0].kind is CellType.BASH and draft.warnings == ()


def test_raw_cells_become_markdown_with_a_warning():
    raw = {"cell_type": "raw", "metadata": {}, "source": "plain"}
    draft = IpynbFormat().loads(ipynb([raw]))
    assert draft.cells[0].kind is CellType.MARKDOWN and "raw" in draft.warnings[0]


def test_text_outputs_are_kept_and_everything_else_is_counted_not_silently_lost():
    outputs = [
        {"output_type": "stream", "name": "stderr", "text": ["oops\n"]},
        {
            "output_type": "execute_result",
            "data": {"text/plain": "42"},
            "execution_count": 1,
            "metadata": {},
        },
        {"output_type": "display_data", "data": {"image/png": "AAAA"}, "metadata": {}},
        {
            "output_type": "error",
            "ename": "NameError",
            "evalue": "x",
            "traceback": ["\x1b[31mTrace\x1b[0m", "line 2"],
        },
    ]
    cell = code("1", outputs=outputs, execution_count=7)
    draft = IpynbFormat().loads(ipynb([cell]))
    got = draft.cells[0]
    assert got.execution_count == 7
    assert got.outputs == (
        Output("stderr", "oops\n"),
        Output("stdout", "42"),
        Output("stderr", "Trace\nline 2\n"),
    )
    assert draft.warnings == ("1 non-text output(s) were dropped",)


def test_an_error_output_without_a_traceback_still_says_what_happened():
    cell = code(
        "1", outputs=[{"output_type": "error", "ename": "E", "evalue": "bad", "traceback": []}]
    )
    assert IpynbFormat().loads(ipynb([cell])).cells[0].outputs == (Output("stderr", "E: bad\n"),)


@pytest.mark.parametrize(
    "text,message",
    [
        ("{", "not valid JSON"),
        ("[]", "top level"),
        ('{"nbformat": 3, "cells": []}', "nbformat 3 is not supported"),
        ('{"nbformat": 4}', "'cells'"),
        ('{"nbformat": 4, "cells": [5]}', "cell 0 is not an object"),
        ('{"nbformat": 4, "cells": [{"cell_type": "weird", "source": ""}]}', "unknown cell_type"),
        ('{"nbformat": 4, "cells": [{"cell_type": "code", "source": 5}]}', "expected text"),
    ],
)
def test_ipynb_refuses_malformed_files_with_a_clear_message(text, message):
    with pytest.raises(ImportFormatError, match=message):
        IpynbFormat().loads(text)


def test_ipynb_sniffing_needs_both_nbformat_and_cells():
    fmt = IpynbFormat()
    assert fmt.sniff('{"nbformat": 4, "cells": []}') and not fmt.sniff('{"cells": []}')
    assert not fmt.sniff("{ pkgs }: pkgs.hello")


# -- .nix text ----------------------------------------------------------------------------
def test_the_nix_file_is_readable_text():
    text = NixFileFormat().dumps(notebook())
    assert text == (
        "# title: Learning let\n# tags: basics, nix\n"
        "\n# %% [markdown]\n# # Title\n#\n# some *text*\n"
        "\n# %% nix json\nlet x = 2;\nin x * 21\n"
        "\n# %% nix mode=instantiate\nderivation {}\n"
        "\n# %% bash\n# echo hi\n# ls\n"
    )


def test_the_nix_file_round_trips_kinds_sources_modes_title_and_tags():
    fmt = NixFileFormat()
    original = notebook()
    draft = fmt.loads(fmt.dumps(original))
    assert (draft.title, draft.tags) == ("Learning let", ("basics", "nix"))
    fields = ("kind", "source", "mode", "json_output")
    assert strip(draft.cells, *fields) == strip(original.cells, *fields)


def test_a_plain_nix_file_with_no_markers_is_one_nix_cell():
    draft = NixFileFormat().loads("{ pkgs ? import <nixpkgs> {} }:\npkgs.hello\n")
    assert draft.title is None and len(draft.cells) == 1
    assert (
        draft.cells[0].kind is CellType.NIX
        and draft.cells[0].source == "{ pkgs ? import <nixpkgs> {} }:\npkgs.hello"
    )


def test_text_before_the_first_marker_becomes_a_leading_nix_cell():
    draft = NixFileFormat().loads("1 + 1\n\n# %% bash\n# echo hi\n")
    assert [(c.kind, c.source) for c in draft.cells] == [
        (CellType.NIX, "1 + 1"),
        (CellType.BASH, "echo hi"),
    ]


def test_an_empty_file_and_a_header_only_file_have_no_cells():
    assert NixFileFormat().loads("").cells == ()
    draft = NixFileFormat().loads("# title: Only a header\n# tags: a, b\n")
    assert draft.cells == () and draft.title == "Only a header" and draft.tags == ("a", "b")


def test_a_bare_marker_means_a_nix_cell_and_options_are_understood():
    text = "# %%\n1\n# %% nix mode=instantiate json=true\n2\n# %% nix json=false\n3\n"
    draft = NixFileFormat().loads(text)
    assert [(c.mode, c.json_output) for c in draft.cells] == [
        (EvalMode.EVAL, False),
        (EvalMode.INSTANTIATE, True),
        (EvalMode.EVAL, False),
    ]


def test_marker_aliases_and_brackets_are_accepted():
    draft = NixFileFormat().loads("# %% [md]\n# hi\n# %% sh\n# ls\n# %% [nix]\n1\n")
    assert [c.kind for c in draft.cells] == [CellType.MARKDOWN, CellType.BASH, CellType.NIX]


def test_an_unknown_cell_kind_names_the_line():
    with pytest.raises(ImportFormatError, match=r"line 3: unknown cell kind 'python'"):
        NixFileFormat().loads("1\n\n# %% python\nprint(1)\n")


def test_windows_line_endings_are_understood():
    draft = NixFileFormat().loads("# %% nix\r\nlet a = 1;\r\nin a\r\n\r\n# %% bash\r\n# ls\r\n")
    assert [c.source for c in draft.cells] == ["let a = 1;\nin a", "ls"]


def test_a_nix_line_that_looks_like_a_marker_cannot_split_a_cell():
    fmt = NixFileFormat()
    tricky = notebook(cells=(Cell("a", CellType.NIX, "1 # keep\n# %% not a marker\n2"),))
    draft = fmt.loads(fmt.dumps(tricky))
    assert len(draft.cells) == 1
    assert draft.cells[0].source.splitlines()[0] == "1 # keep" and draft.cells[0].source.endswith(
        "\n2"
    )


def test_markdown_lines_that_start_with_a_hash_survive_the_comment_prefix():
    fmt = NixFileFormat()
    source = "# Heading\n#tag\n\n   indented\n## sub"
    original = notebook(cells=(Cell("m", CellType.MARKDOWN, source),))
    assert fmt.loads(fmt.dumps(original)).cells[0].source == source


def test_leading_and_trailing_blank_lines_of_a_cell_are_not_significant():
    draft = NixFileFormat().loads("# %% nix\n\n\n1 + 1\n\n\n# %% nix\n2\n")
    assert [c.source for c in draft.cells] == ["1 + 1", "2"]


def test_an_empty_cell_survives():
    fmt = NixFileFormat()
    original = notebook(cells=(Cell("a", CellType.NIX, ""), Cell("b", CellType.NIX, "1")))
    assert [c.source for c in fmt.loads(fmt.dumps(original)).cells] == ["", "1"]


def test_the_nix_format_accepts_anything_so_it_must_sniff_last():
    assert NixFileFormat().sniff("literally anything")
