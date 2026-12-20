"""Reading `nix path-info --json`: every shape Nix has printed, and bad or odd data."""

import copy
import json

import pytest

from nixstudio.closure import (
    ClosureTooLargeError,
    InvalidClosureDataError,
    parse_path_info,
    sample_json,
    sample_names,
)

HELLO = "mfi6v7rpzm8s0ikbab2r6pdh04qnsxsb"
GLIBC = "3dyw8dzj9ab4m8hv5dpyx7zii8d0w6fi"
IDN = "58v59xqfx2nz2krhpfdcjd6nzsyz4rk8"
HELLO_P, GLIBC_P, IDN_P = (
    f"/nix/store/{h}-{n}"
    for h, n in ((HELLO, "hello-2.12.1"), (GLIBC, "glibc-2.38-27"), (IDN, "libidn2-2.3.4"))
)


def info(size, refs=(), deriver=None, **extra):
    return {
        "narHash": "sha256-AAAA",
        "narSize": size,
        "references": list(refs),
        "deriver": deriver,
        "registrationTime": 1700000000,
        "signatures": [],
        "valid": True,
        **extra,
    }


def as_object():  # Nix 2.19 and later
    return {
        HELLO_P: info(226_552, [GLIBC_P, HELLO_P]),
        GLIBC_P: info(31_005_712, [IDN_P, GLIBC_P]),
        IDN_P: info(345_104, []),
    }


def as_list():  # older Nix: a list with the path inside each object
    return [{"path": path, **value} for path, value in as_object().items()]


def base_names(document):
    return {
        k.rsplit("/", 1)[1]: v | {"references": [r.rsplit("/", 1)[1] for r in v["references"]]}
        for k, v in document.items()
    }


SHAPES = {
    "object keyed by path": lambda: as_object(),
    "list of objects": lambda: as_list(),
    "base names (json-format 2)": lambda: base_names(as_object()),
    "wrapped with storeDir": lambda: {"storeDir": "/nix/store", "info": base_names(as_object())},
}


@pytest.mark.parametrize("shape", list(SHAPES))
def test_every_shape_gives_the_same_closure(shape):
    closure = parse_path_info(json.dumps(SHAPES[shape]()))
    assert list(closure.packages) == [
        f"{HELLO}-hello-2.12.1",
        f"{GLIBC}-glibc-2.38-27",
        f"{IDN}-libidn2-2.3.4",
    ]
    hello = closure.packages[f"{HELLO}-hello-2.12.1"]
    assert (hello.pname, hello.version, hello.size, hello.path) == (
        "hello",
        "2.12.1",
        226_552,
        HELLO_P,
    )
    assert hello.references == (f"{GLIBC}-glibc-2.38-27",) and hello.self_reference
    assert closure.warnings == () and closure.store_dir == "/nix/store"


def test_all_shapes_have_the_same_fingerprint():
    prints = {parse_path_info(json.dumps(make())).fingerprint for make in SHAPES.values()}
    assert len(prints) == 1


def test_already_parsed_json_is_accepted_as_well_as_text():
    assert (
        parse_path_info(as_object()).fingerprint
        == parse_path_info(json.dumps(as_object())).fingerprint
    )
    assert len(parse_path_info(as_list()).packages) == 3


def test_a_single_info_object_is_a_closure_of_one():
    only = {"path": GLIBC_P, **info(10, [GLIBC_P])}
    closure = parse_path_info(only)
    assert (
        list(closure.packages) == [f"{GLIBC}-glibc-2.38-27"]
        and closure.packages[f"{GLIBC}-glibc-2.38-27"].self_reference
    )


def test_another_store_directory_is_learned_from_the_data():
    guix = {f"/gnu/store/{HELLO}-hello-2.12.1": info(5, [])}
    closure = parse_path_info(guix)
    assert closure.store_dir == "/gnu/store" and next(
        iter(closure.packages.values())
    ).path.startswith("/gnu/store/")


# -- the fingerprint ----------------------------------------------------------------------
def test_the_fingerprint_ignores_formatting_key_order_and_reference_order():
    original = as_object()
    reordered = {k: original[k] for k in reversed(list(original))}
    shuffled = copy.deepcopy(original)
    shuffled[GLIBC_P]["references"].reverse()
    shuffled[HELLO_P]["references"] = [
        IDN_P,
        HELLO_P,
        GLIBC_P,
    ]  # two real dependencies, other order
    original[HELLO_P]["references"] = [GLIBC_P, IDN_P, HELLO_P]
    texts = [
        json.dumps(original),
        json.dumps(original, indent=4),
        json.dumps(reordered),
        json.dumps(shuffled),
    ]
    assert len({parse_path_info(t).fingerprint for t in texts}) == 1


def test_the_fingerprint_changes_with_a_size_or_a_dependency():
    base = parse_path_info(as_object()).fingerprint
    bigger = as_object()
    bigger[IDN_P]["narSize"] += 1
    rewired = as_object()
    rewired[IDN_P]["references"] = [GLIBC_P]
    assert parse_path_info(bigger).fingerprint != base != parse_path_info(rewired).fingerprint


def test_things_that_do_not_matter_do_not_change_the_fingerprint():
    noisy = as_object()
    for value in noisy.values():
        value["signatures"] = ["cache.nixos.org-1:xyz"]
        value["registrationTime"] = 1
        value["narHash"] = "sha256-different"
        value["somethingNixAddsLater"] = {"nested": True}
    assert parse_path_info(noisy).fingerprint == parse_path_info(as_object()).fingerprint


# -- odd but harmless data ----------------------------------------------------------------
def test_a_path_nix_says_is_not_valid_is_left_out():
    data = {HELLO_P: info(5, []), f"/nix/store/{GLIBC}-glibc-2.38-27": None}
    closure = parse_path_info(data)
    assert list(closure.packages) == [f"{HELLO}-hello-2.12.1"]


@pytest.mark.parametrize("size", [None, "big", -5, 1.5, True, [1]])
def test_a_missing_or_nonsense_size_counts_as_zero_and_is_reported_once(size):
    data = as_object()
    data[IDN_P]["narSize"] = size
    data[GLIBC_P].pop("narSize")
    closure = parse_path_info(data)
    assert closure.packages[f"{IDN}-libidn2-2.3.4"].size == 0
    assert closure.warnings == ("2 paths have no size (narSize); they count as 0 bytes",)


def test_references_to_paths_outside_the_data_are_listed_and_warned_about():
    data = {HELLO_P: info(5, [GLIBC_P, IDN_P])}  # a non-recursive query: dependencies not included
    closure = parse_path_info(data)
    hello = closure.packages[f"{HELLO}-hello-2.12.1"]
    assert hello.references == () and set(hello.missing) == {
        f"{GLIBC}-glibc-2.38-27",
        f"{IDN}-libidn2-2.3.4",
    }
    assert closure.warnings == (
        "2 referenced paths are not in the data: the closure is incomplete (was --recursive used?)",
    )


def test_a_reference_that_is_not_a_store_path_is_skipped_and_counted():
    data = as_object()
    data[IDN_P]["references"] = ["not-a-store-path", 5, None, GLIBC_P]
    closure = parse_path_info(data)
    assert closure.packages[f"{IDN}-libidn2-2.3.4"].references == (f"{GLIBC}-glibc-2.38-27",)
    assert closure.warnings == ("3 references were not store paths and were skipped",)


def test_repeated_references_are_kept_once():
    data = as_object()
    data[HELLO_P]["references"] = [GLIBC_P, GLIBC_P, HELLO_P, HELLO_P]
    assert parse_path_info(data).packages[f"{HELLO}-hello-2.12.1"].references == (
        f"{GLIBC}-glibc-2.38-27",
    )


def test_entries_that_are_not_store_paths_are_skipped_and_counted():
    data = {**as_object(), "/etc/passwd": info(1), "nonsense": info(2)}
    closure = parse_path_info(data)
    assert len(closure.packages) == 3
    assert closure.warnings == ("2 entries were not store paths and were skipped",)


def test_a_repeated_entry_keeps_the_first_and_is_reported():
    listing = as_list() + [{"path": IDN_P, **info(999)}]
    closure = parse_path_info(listing)
    assert closure.packages[f"{IDN}-libidn2-2.3.4"].size == 345_104
    assert closure.warnings == ("1 repeated entries were ignored",)


def test_the_deriver_is_kept_as_a_full_path_when_it_is_a_store_path():
    data = as_object()
    data[HELLO_P]["deriver"] = f"/nix/store/{GLIBC}-hello-2.12.1.drv"
    data[GLIBC_P]["deriver"] = "garbage"
    closure = parse_path_info(data)
    assert (
        closure.packages[f"{HELLO}-hello-2.12.1"].deriver == f"/nix/store/{GLIBC}-hello-2.12.1.drv"
    )
    assert closure.packages[f"{GLIBC}-glibc-2.38-27"].deriver is None


# -- refusals -----------------------------------------------------------------------------
@pytest.mark.parametrize(
    "bad,message",
    [
        ("", "not valid JSON"),
        ("{", "not valid JSON"),
        ("nope", "not valid JSON"),
        ("5", "expected the output of"),
        ('"text"', "expected the output of"),
        ("null", "expected the output of"),
        ("[]", "no store paths"),
        ("{}", "no store paths"),
        ("[1, 2]", "no store paths"),
        ('{"a": "b"}', "no store paths"),
        ('{"/etc/passwd": {"narSize": 1}}', "none of the entries"),
    ],
)
def test_data_that_is_not_path_info_is_refused_with_a_clear_message(bad, message):
    with pytest.raises(InvalidClosureDataError, match=message):
        parse_path_info(bad)


def test_a_closure_beyond_the_limit_is_refused_before_it_is_built():
    big = {f"/nix/store/{GLIBC[:-1]}{c}-p{i}": info(1) for i, c in enumerate("abcdfghijk")}
    with pytest.raises(ClosureTooLargeError, match="10 store paths; the limit is 5"):
        parse_path_info(big, max_paths=5)
    assert len(parse_path_info(big, max_paths=10).packages) == 10


# -- the built-in samples go through the same door ----------------------------------------
@pytest.mark.parametrize("name", sample_names())
def test_every_sample_is_a_complete_valid_closure(name):
    closure = parse_path_info(sample_json(name))
    assert closure.warnings == () and len(closure.packages) >= 5
    assert not any(p.missing for p in closure.packages.values())
    assert all(p.size > 0 for p in closure.packages.values())


def test_a_package_has_the_same_path_in_every_sample_unless_its_dependencies_changed():
    hello, patched = (parse_path_info(sample_json(n)).packages for n in ("hello", "hello-patched"))
    same = {pid for pid in hello if pid in patched}
    assert {hello[p].pname for p in same} == {"libidn2", "libunistring", "xgcc"}  # untouched
    assert {p.pname for pid, p in hello.items() if pid not in patched} == {"hello", "glibc"}
