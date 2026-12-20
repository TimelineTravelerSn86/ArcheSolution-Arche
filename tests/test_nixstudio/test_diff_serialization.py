"""Reading `nix derivation show`: each layout, and bad or odd data."""

import copy
import json

import pytest

from nixstudio.diff import (
    DiffTooLargeError,
    InvalidDerivationDataError,
    derivation_json,
    parse_derivations,
)

H = {
    k: v
    for k, v in zip(
        "abcdef",
        [
            "mfi6v7rpzm8s0ikbab2r6pdh04qnsxsb",
            "3dyw8dzj9ab4m8hv5dpyx7zii8d0w6fi",
            "58v59xqfx2nz2krhpfdcjd6nzsyz4rk8",
            "0123456789abcdfghijklmnpqrsvwxyz",
            "zyxwvsrqpnmlkjihgfdcba9876543210",
            "1111111111111111111111111111111a",
        ],
    )
}


def drv_path(letter, name):
    return f"/nix/store/{H[letter]}-{name}.drv"


def out_path(letter, name):
    return f"/nix/store/{H[letter]}-{name}"


def classic():
    """The layout `nix derivation show` has printed for years."""
    hello, bash = drv_path("a", "hello-2.12.1"), drv_path("b", "bash-5.2p15")
    return {
        hello: {
            "args": ["-e", f"/nix/store/{H['c']}-default-builder.sh"],
            "builder": out_path("b", "bash-5.2p15") + "/bin/bash",
            "env": {
                "name": "hello-2.12.1",
                "pname": "hello",
                "version": "2.12.1",
                "CFLAGS": "-O2",
                "out": out_path("a", "hello-2.12.1"),
            },
            "inputDrvs": {bash: ["out"]},
            "inputSrcs": [f"/nix/store/{H['c']}-default-builder.sh"],
            "outputs": {"out": {"path": out_path("a", "hello-2.12.1")}},
            "system": "x86_64-linux",
        },
        bash: {
            "args": [],
            "builder": "/bin/sh",
            "env": {"name": "bash-5.2p15"},
            "inputDrvs": {},
            "inputSrcs": [],
            "outputs": {"out": {"path": out_path("b", "bash-5.2p15")}},
            "system": "x86_64-linux",
        },
    }


def test_the_classic_layout_is_read_field_by_field():
    ds = parse_derivations(json.dumps(classic()))
    hello = ds.derivations[f"{H['a']}-hello-2.12.1.drv"]
    assert (hello.name, hello.pname, hello.version, hello.system) == (
        "hello-2.12.1",
        "hello",
        "2.12.1",
        "x86_64-linux",
    )
    assert hello.builder.endswith("-bash-5.2p15/bin/bash") and hello.args[0] == "-e"
    assert hello.env["CFLAGS"] == "-O2" and hello.outputs == {"out": out_path("a", "hello-2.12.1")}
    assert hello.input_drvs == {f"{H['b']}-bash-5.2p15.drv": ("out",)}
    assert hello.input_srcs == (f"/nix/store/{H['c']}-default-builder.sh",)
    assert hello.path == drv_path("a", "hello-2.12.1") and hello.id == f"{H['a']}-hello-2.12.1.drv"


def test_the_derivation_nobody_else_needs_is_the_root():
    ds = parse_derivations(classic())
    assert (
        ds.roots == (f"{H['a']}-hello-2.12.1.drv",)
        and len(ds.derivations) == 2
        and ds.warnings == ()
    )


def test_dynamic_derivation_inputs_are_read_too():
    doc = classic()
    hello = doc[drv_path("a", "hello-2.12.1")]
    hello["inputDrvs"] = {
        drv_path("b", "bash-5.2p15"): {"outputs": ["out", "dev"], "dynamicOutputs": {}}
    }
    assert parse_derivations(doc).derivations[f"{H['a']}-hello-2.12.1.drv"].input_drvs == {
        f"{H['b']}-bash-5.2p15.drv": ("out", "dev")
    }


def test_a_wrapper_object_is_unwrapped():
    assert len(parse_derivations({"derivations": classic(), "version": 4}).derivations) == 2


def test_the_newer_layout_with_inputs_and_base_names():
    doc = {}
    for path, value in classic().items():
        base = path.rsplit("/", 1)[1]
        value = copy.deepcopy(value)
        value["inputs"] = {
            "drvs": {k.rsplit("/", 1)[1]: v for k, v in value.pop("inputDrvs").items()},
            "srcs": [s.rsplit("/", 1)[1] for s in value.pop("inputSrcs")],
        }
        doc[base] = value
    ds = parse_derivations(doc)
    hello = ds.derivations[f"{H['a']}-hello-2.12.1.drv"]
    assert (
        hello.input_drvs == {f"{H['b']}-bash-5.2p15.drv": ("out",)} and len(hello.input_srcs) == 1
    )
    assert hello.input_srcs[0].startswith("/nix/store/")  # a full path again


def test_non_string_environment_values_become_text():
    doc = classic()
    doc[drv_path("a", "hello-2.12.1")]["env"].update(
        {"n": 5, "flag": True, "list": ["a", "b"], "none": None}
    )
    env = parse_derivations(doc).derivations[f"{H['a']}-hello-2.12.1.drv"].env
    assert (env["n"], env["flag"], env["list"], env["none"]) == ("5", "true", '["a", "b"]', "null")


def test_missing_fields_default_instead_of_failing():
    doc = {drv_path("a", "bare-1"): {}}
    d = next(iter(parse_derivations(doc).derivations.values()))
    assert (d.system, d.builder, d.args, d.env, d.outputs, d.input_drvs, d.input_srcs) == (
        "",
        "",
        (),
        {},
        {},
        {},
        (),
    )


def test_the_system_falls_back_to_the_environment_and_args_must_be_a_list():
    doc = {drv_path("a", "x-1"): {"env": {"system": "aarch64-linux"}, "args": None}}
    d = next(iter(parse_derivations(doc).derivations.values()))
    assert d.system == "aarch64-linux" and d.args == ()


def test_entries_that_are_not_derivations_are_skipped_and_counted():
    doc = {
        **classic(),
        out_path("a", "not-a-drv"): {},
        "garbage": {},
        drv_path("d", "ok-1"): "not an object",
    }
    ds = parse_derivations(doc)
    assert len(ds.derivations) == 2 and ds.warnings == (
        "3 entries were not derivations and were skipped",
    )


def test_a_dependency_that_is_not_a_derivation_is_ignored():
    doc = classic()
    doc[drv_path("a", "hello-2.12.1")]["inputDrvs"]["/etc/passwd"] = ["out"]
    assert list(parse_derivations(doc).derivations[f"{H['a']}-hello-2.12.1.drv"].input_drvs) == [
        f"{H['b']}-bash-5.2p15.drv"
    ]


@pytest.mark.parametrize(
    "bad,message",
    [
        ("", "not valid JSON"),
        ("{", "not valid JSON"),
        ("[]", "expected the output of"),
        ("5", "expected the output of"),
        ("{}", "no derivations were found"),
        ('{"a": 1}', "no derivations were found"),
        (json.dumps({out_path("a", "x"): {}}), "no derivations were found"),
    ],
)
def test_data_that_is_not_derivation_output_is_refused_with_a_clear_message(bad, message):
    with pytest.raises(InvalidDerivationDataError, match=message):
        parse_derivations(bad)


def test_too_many_derivations_are_refused():
    with pytest.raises(DiffTooLargeError, match="2 derivations; the limit is 1"):
        parse_derivations(classic(), max_derivations=1)


@pytest.mark.parametrize("sample", ["hello", "hello-patched"])
def test_the_samples_are_valid_documents_with_one_root(sample):
    ds = parse_derivations(derivation_json(sample))
    assert (
        len(ds.roots) == 1
        and ds.derivations[ds.roots[0]].name == "hello-2.12.1"
        and ds.warnings == ()
    )
    assert all(d.input_srcs is not None for d in ds.derivations.values())
