"""The rules every title, tag, source, id and limit must satisfy."""

import pytest

from nixstudio.notebooks import (
    InvalidNotebookError,
    LimitExceededError,
    NotebooksConfig,
)
from nixstudio.notebooks.validation import Rules, newlines, valid_id


def rules(**settings):
    from types import SimpleNamespace

    return Rules(NotebooksConfig(SimpleNamespace(**settings) if settings else None))


# -- titles -------------------------------------------------------------------------------
def test_a_title_is_trimmed_and_its_inner_whitespace_collapsed():
    assert rules().title("  Learning \t let\n in  ") == "Learning let in"


@pytest.mark.parametrize("bad", ["", "   ", "\n\t"])
def test_an_empty_title_is_refused(bad):
    with pytest.raises(InvalidNotebookError, match="empty"):
        rules().title(bad)


def test_a_title_must_be_text_without_control_characters():
    with pytest.raises(InvalidNotebookError, match="text"):
        rules().title(42)
    with pytest.raises(InvalidNotebookError, match="control"):
        rules().title("bad\x00title")


def test_titles_in_any_script_and_with_emoji_are_fine():
    assert rules().title("یادگیری نیکس ❄️") == "یادگیری نیکس ❄️"


def test_the_title_length_limit_is_read_live():
    config = type("S", (), {"notebooks_max_title_length": 5})()
    strict = Rules(NotebooksConfig(config))
    assert strict.title("12345") == "12345"
    with pytest.raises(LimitExceededError, match="limit is 5"):
        strict.title("123456")
    config.notebooks_max_title_length = 6  # changing the settings changes the next call
    assert strict.title("123456") == "123456"


# -- tags ---------------------------------------------------------------------------------
def test_tags_are_lowercased_hyphenated_deduplicated_and_sorted():
    assert rules().tags(["Nix Flakes", "basics", "NIX  flakes", "A"]) == (
        "a",
        "basics",
        "nix-flakes",
    )


@pytest.mark.parametrize("bad", ["", "  ", 7])
def test_a_bad_tag_is_refused(bad):
    with pytest.raises(InvalidNotebookError):
        rules().tags([bad])


def test_tag_count_and_length_are_limited():
    with pytest.raises(LimitExceededError, match="tags"):
        rules(notebooks_max_tags=2).tags(["a", "b", "c"])
    with pytest.raises(LimitExceededError, match="longer than 3"):
        rules(notebooks_max_tag_length=3).tag("abcd")
    assert rules(notebooks_max_tags=2).tags(["a", "A", "b"]) == ("a", "b")  # dupes do not count


# -- source -------------------------------------------------------------------------------
def test_line_endings_are_normalised():
    assert newlines("a\r\nb\rc\n") == "a\nb\nc\n"
    assert rules().source("a\r\nb") == "a\nb"


def test_a_nul_character_is_refused_because_sqlite_text_cannot_hold_it():
    with pytest.raises(InvalidNotebookError, match="NUL"):
        rules().source("a\x00b")


def test_source_must_be_text_and_within_the_byte_limit():
    with pytest.raises(InvalidNotebookError):
        rules().source(None)
    small = rules(notebooks_max_cell_bytes=4)
    assert small.source("abcd") == "abcd"
    with pytest.raises(LimitExceededError, match="5 bytes"):
        small.source("abcde")
    with pytest.raises(LimitExceededError):
        small.source("éé!")  # 5 bytes in UTF-8 even though it is 3 characters


# -- metadata -----------------------------------------------------------------------------
def test_metadata_must_be_a_plain_json_object_and_comes_back_as_a_copy():
    original = {"a": [1, {"b": None}]}
    result = rules().metadata(original)
    assert result == original and result is not original
    assert rules().metadata(None) == {}


@pytest.mark.parametrize("bad", [[1], "x", 3])
def test_metadata_that_is_not_an_object_is_refused(bad):
    with pytest.raises(InvalidNotebookError, match="object"):
        rules().metadata(bad)


def test_metadata_with_non_json_values_is_refused():
    for value in ({"a": {1, 2}}, {"a": float("nan")}, {"a": object()}):
        with pytest.raises(InvalidNotebookError, match="JSON"):
            rules().metadata(value)


def test_metadata_size_is_limited():
    with pytest.raises(LimitExceededError):
        rules(notebooks_max_metadata_bytes=10).metadata({"key": "x" * 20})


# -- ids ----------------------------------------------------------------------------------
@pytest.mark.parametrize("good", ["a", "cell-1", "A_b-9", "x" * 64])
def test_ids_that_nbformat_would_accept_are_valid(good):
    assert valid_id(good)


@pytest.mark.parametrize("bad", ["", "has space", "x" * 65, "slash/", "é", None, 5])
def test_other_ids_are_not(bad):
    assert not valid_id(bad)


def test_a_given_id_is_kept_if_usable_otherwise_replaced_and_never_repeated():
    r = rules()
    assert r.cell_id("mine", set()) == "mine"
    taken = {"mine"}
    fresh = r.cell_id("mine", taken)  # already used
    assert fresh != "mine" and valid_id(fresh)
    assert valid_id(r.cell_id("bad id", set())) and valid_id(r.cell_id(None, set()))


def test_generated_ids_skip_ones_already_taken():
    sequence = iter(["dup", "dup", "fresh"])
    r = Rules(NotebooksConfig(None), new_cell_id=lambda: next(sequence))
    assert r.cell_id(None, {"dup"}) == "fresh"


# -- counts and paging --------------------------------------------------------------------
def test_cell_count_and_notebook_size_limits():
    r = rules(notebooks_max_cells=3, notebooks_max_notebook_bytes=10)
    r.cell_count(3)
    r.notebook_bytes(10)
    with pytest.raises(LimitExceededError, match="4 cells"):
        r.cell_count(4)
    with pytest.raises(LimitExceededError, match="11 bytes"):
        r.notebook_bytes(11)


def test_page_sizes_default_clamp_and_reject_nonsense():
    r = rules(notebooks_default_page_size=10, notebooks_max_page_size=20)
    assert r.limit(None) == 10 and r.limit(5) == 5 and r.limit(500) == 20
    with pytest.raises(InvalidNotebookError):
        r.limit(0)
    with pytest.raises(InvalidNotebookError):
        r.offset(-1)
    assert r.offset(0) == 0 and r.offset(40) == 40


def test_a_default_page_larger_than_the_maximum_is_clamped():
    assert rules(notebooks_default_page_size=100, notebooks_max_page_size=20).limit(None) == 20
