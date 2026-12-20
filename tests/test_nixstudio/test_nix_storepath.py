"""Store paths: parsing, naming, sizes and version order."""

import itertools

import pytest

from nixstudio.nix import (
    StorePath,
    compare_versions,
    human_size,
    inside_store,
    parse_name,
    parse_store_path,
)

HASH = "mfi6v7rpzm8s0ikbab2r6pdh04qnsxsb"


# -- parsing ------------------------------------------------------------------------------
def test_a_store_path_is_taken_apart_and_put_back_together():
    path = parse_store_path(f"/nix/store/{HASH}-hello-2.12.1")
    assert path == StorePath("/nix/store", HASH, "hello-2.12.1")
    assert (path.base, path.path, path.is_derivation) == (
        f"{HASH}-hello-2.12.1",
        f"/nix/store/{HASH}-hello-2.12.1",
        False,
    )
    assert path.package == ("hello", "2.12.1")


def test_a_bare_base_name_is_accepted_and_gets_the_default_store_dir():
    assert parse_store_path(f"{HASH}-glibc-2.38-27").path == f"/nix/store/{HASH}-glibc-2.38-27"
    assert parse_store_path(f"{HASH}-x", "/gnu/store").store_dir == "/gnu/store"


def test_another_store_directory_is_kept():
    assert parse_store_path(f"/gnu/store/{HASH}-guile-3.0").store_dir == "/gnu/store"


def test_a_derivation_knows_it_and_names_its_package_without_the_suffix():
    drv = parse_store_path(f"/nix/store/{HASH}-hello-2.12.1.drv")
    assert drv.is_derivation and drv.package == ("hello", "2.12.1")


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "hello",
        "/nix/store/",
        "/nix/store/short-hello",
        f"/nix/store/{HASH}",  # no name
        f"/nix/store/{HASH}-",  # empty name
        "/nix/store/" + HASH.replace("m", "e", 1) + "-x",  # 'e' is not in the alphabet
        "/nix/store/" + HASH.replace("m", "o", 1) + "-x",
        "/nix/store/" + HASH.replace("m", "u", 1) + "-x",
        "/nix/store/" + HASH.replace("m", "t", 1) + "-x",
        f"/nix/store/{HASH}x-name",  # 33 characters
        f"/nix/store/{HASH}-na me",  # a space
        f"/nix/store/{HASH}-name/bin/x",  # a file inside, not a store path
        None,
        5,
        b"bytes",
        ["list"],
    ],
)
def test_things_that_are_not_store_paths_are_not_parsed(bad):
    assert parse_store_path(bad) is None


def test_a_file_inside_a_store_path_is_traced_to_its_store_path():
    assert inside_store(f"/nix/store/{HASH}-hello-2.12.1/bin/hello").base == f"{HASH}-hello-2.12.1"
    assert inside_store(f"/nix/store/{HASH}-hello-2.12.1").name == "hello-2.12.1"
    assert inside_store("/etc/passwd") is None
    assert inside_store("/nix/store/not-a-path/bin") is None
    assert inside_store(f"/nix/store{HASH}-x") is None  # no separator
    assert inside_store(f"/gnu/store/{HASH}-x/y", "/gnu/store").name == "x"


# -- names --------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "name,expected",
    [
        ("glibc-2.38-27", ("glibc", "2.38-27")),
        ("hello-2.12.1", ("hello", "2.12.1")),
        ("python3.12-numpy-1.26.4", ("python3.12-numpy", "1.26.4")),
        ("gcc-wrapper-13.2.0", ("gcc-wrapper", "13.2.0")),
        ("xgcc-13.2.0-libgcc", ("xgcc", "13.2.0-libgcc")),
        ("source", ("source", "")),
        ("stdenv-linux", ("stdenv-linux", "")),
        ("bash-5.2p15", ("bash", "5.2p15")),
        ("a-b-c", ("a-b-c", "")),
        ("x-1", ("x", "1")),
        ("-1", ("", "1")),
        ("name-", ("name-", "")),
        ("", ("", "")),
    ],
)
def test_the_version_starts_at_the_first_dash_before_a_digit(name, expected):
    assert parse_name(name) == expected


# -- sizes --------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "size,text",
    [
        (0, "0 B"),
        (1, "1 B"),
        (1023, "1023 B"),
        (1024, "1.0 KiB"),
        (1536, "1.5 KiB"),
        (1024**2, "1.0 MiB"),
        (31_005_712, "29.6 MiB"),
        (1024**3, "1.0 GiB"),
        (1024**4, "1.0 TiB"),
        (5 * 1024**5, "5120.0 TiB"),
    ],
)
def test_sizes_are_shown_in_binary_units_with_one_decimal(size, text):
    assert human_size(size) == text


def test_a_negative_size_keeps_its_sign():
    assert human_size(-2048) == "-2.0 KiB"


# -- versions -----------------------------------------------------------------------------
@pytest.mark.parametrize(
    "older,newer",
    [
        ("2.38-27", "2.39-5"),
        ("1.0", "1.0.1"),
        ("1.0pre", "1.0"),
        ("1.9", "1.10"),
        ("5.2p14", "5.2p15"),
        ("1.0a", "1.0b"),
        ("1.2.3", "1.2.4"),
        ("0.9", "1.0"),
        ("2.0", "10.0"),
        ("1.0-1", "1.0-2"),
        ("3.0.12", "3.1.0"),
    ],
)
def test_versions_are_ordered_the_way_nix_orders_them(older, newer):
    assert compare_versions(older, newer) == -1
    assert compare_versions(newer, older) == 1


def test_only_pre_counts_as_a_pre_release_exactly_as_in_nix():
    # Nix's own rule: a version that runs out first is smaller, except against "pre"
    assert compare_versions("1.0", "1.0rc1") == -1
    assert compare_versions("1.0pre", "1.0") == -1 and compare_versions("1.0pre1", "1.0") == -1


def test_equal_versions_compare_equal_whatever_the_separators():
    assert compare_versions("1.2.3", "1.2.3") == 0
    assert compare_versions("1.2-3", "1.2.3") == 0
    assert compare_versions("", "") == 0


def test_the_order_is_a_proper_order():
    versions = ["0.9", "1.0pre", "1.0", "1.0.1", "1.9", "1.10", "2.0", "2.38-27", "2.39-5"]
    for a, b, c in itertools.product(versions, repeat=3):
        if compare_versions(a, b) <= 0 and compare_versions(b, c) <= 0:
            assert compare_versions(a, c) <= 0  # transitive
    for a, b in itertools.product(versions, repeat=2):
        assert compare_versions(a, b) == -compare_versions(b, a)  # antisymmetric
    assert (
        sorted(versions[::-1], key=__import__("functools").cmp_to_key(compare_versions)) == versions
    )
