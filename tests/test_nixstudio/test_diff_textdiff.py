"""How two values differ: word by word, line by line, and what is only a changed hash."""

import pytest

from nixstudio.diff import diff_value, normalize_hashes

H1, H2 = "mfi6v7rpzm8s0ikbab2r6pdh04qnsxsb", "3dyw8dzj9ab4m8hv5dpyx7zii8d0w6fi"


def kinds(ops):
    return [(op.kind, op.text) for op in ops]


# -- tokens (short, single-line values: flags) --------------------------------------------
def test_a_changed_flag_shows_as_one_delete_and_one_insert():
    diff = diff_value("-O2 -g -Wall", "-O3 -g -Wall")
    assert diff.style == "tokens" and not diff.hunks
    assert kinds(diff.ops) == [("delete", "-O2"), ("insert", "-O3"), ("equal", " -g -Wall")]


def test_an_added_flag_in_the_middle_is_an_insert_between_equal_runs():
    assert kinds(diff_value("-O2 -g -Wall", "-O2 -g -fstack-protector -Wall").ops) == [
        ("equal", "-O2 -g "),
        ("insert", "-fstack-protector "),
        ("equal", "-Wall"),
    ]


def test_a_removed_flag_is_a_delete():
    assert kinds(diff_value("a b c", "a c").ops) == [
        ("equal", "a "),
        ("delete", "b "),
        ("equal", "c"),
    ]


def test_from_nothing_to_something_and_back():
    assert kinds(diff_value("", "--enable-hardening").ops) == [("insert", "--enable-hardening")]
    assert kinds(diff_value("--enable-hardening", "").ops) == [("delete", "--enable-hardening")]


def test_the_ops_always_rebuild_both_sides():
    a, b = "-O2 -g  -DX=1\t-Wall", "-O3  -g -Wall -DY"
    ops = diff_value(a, b).ops
    assert "".join(o.text for o in ops if o.kind != "insert") == a
    assert "".join(o.text for o in ops if o.kind != "delete") == b


def test_unicode_and_odd_spacing_survive():
    ops = diff_value("héllo  wörld ❄", "héllo  wörld ☃").ops
    assert kinds(ops) == [("equal", "héllo  wörld "), ("delete", "❄"), ("insert", "☃")]


# -- lines (multi-line values: scripts) ---------------------------------------------------
SCRIPT_A = "\n".join(f"line {i}" for i in range(1, 11))


def test_a_changed_line_comes_with_its_context_in_one_hunk():
    changed = SCRIPT_A.replace("line 5", "LINE FIVE")
    diff = diff_value(SCRIPT_A, changed, context=2)
    assert diff.style == "lines" and not diff.ops and len(diff.hunks) == 1
    hunk = diff.hunks[0]
    assert (hunk.a_start, hunk.b_start) == (3, 3)
    assert kinds(hunk.ops) == [
        ("equal", "line 3"),
        ("equal", "line 4"),
        ("delete", "line 5"),
        ("insert", "LINE FIVE"),
        ("equal", "line 6"),
        ("equal", "line 7"),
    ]


def test_two_far_apart_changes_are_two_hunks_and_close_ones_merge():
    far = SCRIPT_A.replace("line 1\n", "FIRST\n").replace("line 10", "LAST")
    assert len(diff_value(SCRIPT_A, far, context=1).hunks) == 2
    near = SCRIPT_A.replace("line 4", "X").replace("line 6", "Y")
    assert len(diff_value(SCRIPT_A, near, context=2).hunks) == 1


def test_context_of_zero_gives_only_the_changed_lines():
    changed = SCRIPT_A.replace("line 5", "LINE FIVE")
    assert kinds(diff_value(SCRIPT_A, changed, context=0).hunks[0].ops) == [
        ("delete", "line 5"),
        ("insert", "LINE FIVE"),
    ]


def test_added_and_removed_lines():
    assert kinds(diff_value("a\nb", "a\nb\nc", context=0).hunks[0].ops) == [("insert", "c")]
    assert kinds(diff_value("a\nb\nc", "a\nc", context=0).hunks[0].ops) == [("delete", "b")]


def test_a_value_that_gained_a_newline_is_compared_by_lines():
    assert diff_value("one two", "one\ntwo").style == "lines"


def test_identical_multi_line_values_have_no_hunks():
    assert diff_value(SCRIPT_A, SCRIPT_A).hunks == ()


# -- hashes -------------------------------------------------------------------------------
def test_store_path_hashes_are_blanked_by_normalising():
    assert normalize_hashes(f"/nix/store/{H1}-bash/bin/bash") == "/nix/store/#-bash/bin/bash"
    assert (
        normalize_hashes(f"-I/nix/store/{H1}-a/include -L/nix/store/{H2}-b/lib")
        == "-I/nix/store/#-a/include -L/nix/store/#-b/lib"
    )
    assert normalize_hashes("no paths here") == "no paths here"
    unchanged = f"{H1}-not-after-a-slash"  # a hash outside a path is left alone
    assert normalize_hashes(unchanged) == unchanged


def test_a_value_that_differs_only_in_hashes_is_marked_so():
    diff = diff_value(f"/nix/store/{H1}-bash/bin/bash", f"/nix/store/{H2}-bash/bin/bash")
    assert diff.only_hashes
    assert not diff_value(
        f"/nix/store/{H1}-bash/bin/bash", f"/nix/store/{H2}-dash/bin/dash"
    ).only_hashes
    assert not diff_value("-O2", "-O3").only_hashes
    assert not diff_value("same", "same").only_hashes  # identical is not "only hashes"


def test_multi_line_values_can_be_hash_only_too():
    a = f"cd /nix/store/{H1}-src\nmake"
    b = f"cd /nix/store/{H2}-src\nmake"
    assert diff_value(a, b).only_hashes


# -- limits -------------------------------------------------------------------------------
def test_very_long_values_are_cut_and_say_so():
    diff = diff_value("x" * 50, "y" * 50, max_chars=10)
    assert diff.truncated and "".join(o.text for o in diff.ops if o.kind != "insert") == "x" * 10
    assert not diff_value("x" * 5, "y" * 5, max_chars=10).truncated


@pytest.mark.parametrize("a,b", [("", ""), ("a", "a"), (" ", "  ")])
def test_trivial_inputs_do_not_break_it(a, b):
    diff_value(a, b).to_dict()


def test_a_diff_is_plain_data():
    data = diff_value("a b", "a c").to_dict()
    assert data == {
        "style": "tokens",
        "ops": [
            {"op": "equal", "text": "a "},
            {"op": "delete", "text": "b"},
            {"op": "insert", "text": "c"},
        ],
        "hunks": [],
        "only_hashes": False,
        "truncated": False,
    }
