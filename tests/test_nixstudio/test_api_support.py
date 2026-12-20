"""The framework-free helpers the notebook routes use to shape answers and file headers."""

from urllib.parse import unquote

from nixstudio.api.support import (
    change_dict,
    content_disposition,
    import_dict,
    page_dict,
    run_dict,
)
from nixstudio.notebooks import (
    Cell,
    CellRun,
    CellType,
    Change,
    LastRun,
    Notebook,
    NotebookSummary,
    Output,
    Page,
)
from nixstudio.runner import Execution


def cell(**kw):
    return Cell("c1", CellType.NIX, "1 + 1", **kw)


def test_a_page_lists_its_items_as_plain_data_with_the_paging_numbers():
    summary = NotebookSummary("n", "T", ("a", "b"), 2, 1.0, 2.0, 3)
    assert page_dict(Page((summary,), 10, 5, 5)) == {
        "items": [
            {
                "id": "n",
                "title": "T",
                "tags": ["a", "b"],
                "cell_count": 2,
                "created_at": 1.0,
                "updated_at": 2.0,
                "revision": 3,
            }
        ],
        "total": 10,
        "limit": 5,
        "offset": 5,
    }


def test_a_change_carries_the_revision_and_the_cell_if_any():
    assert change_dict(Change(4, 9.0)) == {"revision": 4, "updated_at": 9.0, "cell": None}
    assert change_dict(Change(4, 9.0, cell()))["cell"]["source"] == "1 + 1"


def test_a_run_pairs_the_cell_with_what_the_runner_said():
    execution = Execution("simulated", "nix-instantiate", "2\n", "", 0, 3.0)
    run = CellRun(cell(outputs=(Output("stdout", "2\n"),)), execution, stored=True)
    data = run_dict(run)
    assert (
        data["stored"] is True and data["execution"]["stdout"] == "2\n" and data["execution"]["ok"]
    )
    assert data["cell"]["outputs"] == [{"stream": "stdout", "text": "2\n"}]


def test_a_cell_exposes_last_run_with_a_derived_ok_flag():
    last = LastRun("simulated", "cmd", 1, 2.0, False, False, 5.0)
    shown = cell(last_run=last).to_dict()["last_run"]
    assert (
        shown["ok"] is False
        and shown["exit_code"] == 1
        and set(shown)
        == {
            "runner",
            "command",
            "exit_code",
            "duration_ms",
            "timed_out",
            "truncated",
            "ran_at",
            "ok",
        }
    )


def test_an_import_answer_has_the_notebook_and_any_warnings():
    notebook = Notebook("n", "demo", "T", (cell(),), ("a",), {}, 1, 0, 1.0, 1.0)
    data = import_dict(notebook, ("one thing was lost",))
    assert data["warnings"] == ["one thing was lost"] and data["notebook"]["cells"][0]["id"] == "c1"
    assert "owner" not in data["notebook"]  # who owns it is not part of the public shape


def test_a_download_header_has_a_safe_ascii_name_and_the_real_one_encoded():
    header = content_disposition("My notes.ipynb")
    assert header == "attachment; filename=\"My_notes.ipynb\"; filename*=UTF-8''My%20notes.ipynb"


def test_a_name_in_another_script_survives_in_the_encoded_part():
    header = content_disposition("یادگیری.nix")
    assert 'filename="' in header and "filename*=UTF-8''" in header
    assert unquote(header.split("filename*=UTF-8''")[1]) == "یادگیری.nix"


def test_a_name_that_could_break_the_header_is_neutralised():
    header = content_disposition('x"; evil=1\r\n.json')
    first = header.split(";")[1]
    assert (
        '"' not in first.split("=", 1)[1].strip('"') and "\n" not in header and "\r" not in header
    )
    assert content_disposition("???").startswith('attachment; filename="notebook"')
