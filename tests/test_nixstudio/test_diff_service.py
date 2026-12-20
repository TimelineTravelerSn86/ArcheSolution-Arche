"""The diff service on the real stack, with a stand-in nix."""

import asyncio
import json
import os
import shutil
import stat
from types import SimpleNamespace

import pytest

from arche.engine.presets import standard
from arche.pool.errors import PoolFullError
from arche.settings import EnvSource, SettingsApi
from nixstudio.closure import ClosureApi, SourceSpec, sample_json
from nixstudio.diff import (
    DEFAULT_FLAG_KEYS,
    DerivationNotFoundError,
    DiffApi,
    DiffConfig,
    DiffProtocol,
    DiffSettings,
    DiffSourceNotAllowedError,
    DiffTooLargeError,
    DiffUnavailableError,
    InvalidDerivationDataError,
    derivation_json,
    sample_names,
)
from nixstudio.nix import NixApi, NixCommandError, NixTargetNotAllowedError

HASH = "mfi6v7rpzm8s0ikbab2r6pdh04qnsxsb"
needs_bash = pytest.mark.skipif(shutil.which("bash") is None, reason="bash is not installed")
A, B = SourceSpec(path="sample:hello"), SourceSpec(path="sample:hello-patched")

SCRIPT = """#!/usr/bin/env bash
printf '%s\\n' "$@" >> "{log}"
case "$*" in
  *--version*) echo "nix (Nix) 2.24.9" ;;
  *broken*) echo "error: path is not valid" >&2; exit 1 ;;
  *patched*) cat "{patched}" ;;
  *derivation*) cat "{plain}" ;;
esac
"""


def install_nix(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "calls.log"
    (tmp_path / "plain.json").write_text(derivation_json("hello"))
    (tmp_path / "patched.json").write_text(derivation_json("hello-patched"))
    script = bin_dir / "nix"
    script.write_text(
        SCRIPT.format(log=log, plain=tmp_path / "plain.json", patched=tmp_path / "patched.json")
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return log


def scenario(body, env=None, closure=True, with_nix=True):
    environ = {"ARCHE_LOG_CONSOLE": "false", **(env or {})}
    if not with_nix:
        environ["ARCHE_NIX_COMMAND"] = "no-such-nix-anywhere"
    engine = standard(settings=SettingsApi(sources=[EnvSource(environ=environ)])).use(NixApi())
    if closure:
        engine.use(ClosureApi())
    engine.use(DiffApi())

    async def main():
        async with engine:
            return await body(engine.get(DiffProtocol), engine)

    return asyncio.run(main())


# -- derivations --------------------------------------------------------------------------
def test_the_samples_need_no_nix():
    async def body(svc, engine):
        return await svc.derivations(A, B)

    result = scenario(body, with_nix=False)
    assert [(v.pname, v.a, v.b) for v in result.summary.upgraded] == [
        ("glibc", "2.38-27", "2.39-5")
    ]
    assert [(f.key) for f in result.summary.flags] == ["CFLAGS", "configureFlags"]


def test_pasted_derivation_json_is_read_as_text_or_as_parsed_json():
    async def body(svc, engine):
        text = await svc.derivations(
            SourceSpec(json=derivation_json("hello")),
            SourceSpec(json=derivation_json("hello-patched")),
        )
        parsed = await svc.derivations(
            SourceSpec(json=json.loads(derivation_json("hello"))),
            SourceSpec(json=json.loads(derivation_json("hello-patched"))),
        )
        return text, parsed

    text, parsed = scenario(body)
    assert text.to_dict() == parsed.to_dict()


def test_a_derivation_can_be_compared_with_itself():
    async def body(svc, engine):
        return await svc.derivations(A, A)

    assert scenario(body).root.identical


def test_nothing_to_read_bad_data_and_too_much_data_are_refused():
    async def body(svc, engine):
        with pytest.raises(InvalidDerivationDataError, match="`json`, or a `path`"):
            await svc.derivations(SourceSpec(), A)
        with pytest.raises(InvalidDerivationDataError, match="path is empty"):
            await svc.derivations(SourceSpec(path="  "), A)
        with pytest.raises(InvalidDerivationDataError, match="not valid JSON"):
            await svc.derivations(SourceSpec(json="{"), A)
        with pytest.raises(DiffTooLargeError, match="bytes; the limit is 300"):
            await svc.derivations(SourceSpec(json=derivation_json("hello")), A)
        with pytest.raises(DiffTooLargeError, match="derivations; the limit is 3"):
            await svc.derivations(A, B)

    scenario(body, {"ARCHE_DIFF_MAX_INPUT_BYTES": "300", "ARCHE_DIFF_MAX_DERIVATIONS": "3"})


def test_the_samples_can_be_switched_off_and_an_unknown_one_lists_the_real_ones():
    async def refused(svc, engine):
        with pytest.raises(DiffSourceNotAllowedError, match="switched off"):
            await svc.derivations(A, B)
        assert svc.status().samples == ()

    scenario(refused, {"ARCHE_DIFF_SAMPLES": "false"})

    async def unknown(svc, engine):
        with pytest.raises(
            InvalidDerivationDataError, match="no sample 'nope'.*hello, hello-patched"
        ):
            await svc.derivations(SourceSpec(path="sample:nope"), A)

    scenario(unknown)


def test_a_document_with_several_top_level_derivations_needs_a_choice():
    both = {**json.loads(derivation_json("hello")), **json.loads(derivation_json("hello-patched"))}

    async def body(svc, engine):
        with pytest.raises(DerivationNotFoundError, match="top-level derivations"):
            await svc.derivations(SourceSpec(json=both), A)
        patched_root = next(
            p
            for p in both
            if p.endswith("-hello-2.12.1.drv") and p not in json.loads(derivation_json("hello"))
        )
        chosen = await svc.derivations(SourceSpec(json=both), A, root_a=patched_root)
        return chosen.root.a.path == patched_root

    assert scenario(body) is True


def test_what_to_compare_and_how_deep_come_from_the_request_and_the_settings():
    async def body(svc, engine):
        shallow = await svc.derivations(A, B, max_depth=1)
        flat = await svc.derivations(A, B, recursive=False)
        return shallow, flat

    shallow, flat = scenario(body)
    assert shallow.summary.compared == 1 and shallow.summary.stopped_early
    assert flat.summary.compared == 1 and not flat.summary.stopped_early
    assert [i.kind for i in flat.root.inputs][:2] == ["upgraded", "added"]


def test_which_variables_are_flags_context_and_limits_are_live_settings():
    async def body(svc, engine):
        engine.get(DiffSettings)
        return await svc.derivations(A, B)

    result = scenario(body, {"ARCHE_DIFF_FLAG_KEYS": "doCheck", "ARCHE_DIFF_MAX_NODES": "2"})
    assert (
        result.summary.flags == () and result.summary.compared == 2 and result.summary.stopped_early
    )


def test_changing_the_flag_setting_at_runtime_applies_to_the_next_diff():
    async def body(svc, engine):
        settings = engine.get(DiffSettings)
        first = await svc.derivations(A, B)
        engine.get(
            __import__("arche.settings", fromlist=["SettingsProtocol"]).SettingsProtocol
        ).set("diff_flag_keys", "nothing")
        second = await svc.derivations(A, B)
        return len(first.summary.flags), len(second.summary.flags), settings.diff_flag_keys

    assert scenario(body) == (2, 0, "nothing")


# -- asking nix ---------------------------------------------------------------------------
@needs_bash
def test_a_derivation_is_asked_of_nix_recursively_by_default(tmp_path, monkeypatch):
    log = install_nix(tmp_path, monkeypatch)

    async def body(svc, engine):
        return await svc.derivations(
            SourceSpec(path=f"/nix/store/{HASH}-hello-2.12.1.drv"),
            SourceSpec(path=f"/nix/store/{HASH}-patched.drv"),
        )

    result = scenario(body)
    assert result.summary.upgraded[0].pname == "glibc"
    calls = log.read_text().split("--extra-experimental-features")
    asked = [c.split() for c in calls if "derivation" in c]
    assert all(
        c[:5] == ["nix-command", "derivation", "show", "--recursive", asked[0][-1]]
        or "--recursive" in c
        for c in asked
    )
    assert sorted(c[-1] for c in asked) == [
        f"/nix/store/{HASH}-hello-2.12.1.drv",
        f"/nix/store/{HASH}-patched.drv",
    ]


@needs_bash
def test_without_recursion_nix_is_not_asked_for_the_whole_tree(tmp_path, monkeypatch):
    log = install_nix(tmp_path, monkeypatch)

    async def body(svc, engine):
        return await svc.derivations(
            SourceSpec(path=f"/nix/store/{HASH}-x.drv"),
            SourceSpec(path=f"/nix/store/{HASH}-patched.drv"),
            recursive=False,
        )

    scenario(body)
    assert "--recursive" not in log.read_text()


@needs_bash
def test_nix_refusing_and_targets_that_may_not_be_asked_about(tmp_path, monkeypatch):
    log = install_nix(tmp_path, monkeypatch)

    async def body(svc, engine):
        with pytest.raises(NixCommandError, match="is not valid"):
            await svc.derivations(SourceSpec(path=f"/nix/store/{HASH}-broken.drv"), A)
        for target in ("nixpkgs#hello", "-v", "/etc/passwd"):
            with pytest.raises(NixTargetNotAllowedError):
                await svc.derivations(SourceSpec(path=target), A)

    scenario(body)
    assert log.read_text().count("derivation") == 1  # only the first (allowed) target reached nix


def test_without_nix_a_path_gets_a_helpful_refusal():
    async def body(svc, engine):
        with pytest.raises(DiffUnavailableError, match="paste the output of `nix derivation show"):
            await svc.derivations(SourceSpec(path=f"/nix/store/{HASH}-x.drv"), A)
        assert svc.status().nix_available is False

    scenario(body, with_nix=False)


# -- closures -----------------------------------------------------------------------------
def test_closures_are_compared_through_the_closure_module_with_any_source():
    async def body(svc, engine):
        by_path = await svc.closures(A, B)
        by_json = await svc.closures(
            SourceSpec(json=sample_json("hello")), SourceSpec(json=sample_json("hello-patched"))
        )
        return by_path, by_json

    by_path, by_json = scenario(body)
    assert by_path.to_dict() == by_json.to_dict() and by_path.delta == 1_951_304


def test_comparing_closures_without_the_closure_module_says_so():
    async def body(svc, engine):
        with pytest.raises(DiffUnavailableError, match="needs the closure module"):
            await svc.closures(A, B)
        assert (await svc.derivations(A, B)).summary.compared == 4  # derivations still work

    scenario(body, closure=False)


# -- the pool -----------------------------------------------------------------------------
def test_a_full_pool_is_a_clean_refusal():
    class Full:
        closed = False

        def with_options(self, **options):
            return self

        async def run(self, fn, *a, **k):
            raise PoolFullError("thread", 4)

    async def body(svc, engine):
        svc.use_pool(Full())
        with pytest.raises(DiffUnavailableError, match="pool is full"):
            await svc.derivations(A, B)

    scenario(body)


# -- the engine ---------------------------------------------------------------------------
def test_the_module_declares_its_optional_needs_and_eight_settings():
    spec = DiffApi.spec
    assert spec.provides == (DiffProtocol,) and spec.requires == ()
    assert {p.__name__ for p in spec.optional} == {
        "DiffSettings",
        "LoggerProtocol",
        "NixProtocol",
        "PoolProtocol",
        "ClosureProtocol",
    }
    assert DiffApi.sections == ((DiffConfig, DiffSettings),)
    assert {s.key for s in DiffConfig.specs()} == {
        "diff_max_input_bytes",
        "diff_max_derivations",
        "diff_max_depth",
        "diff_max_nodes",
        "diff_context_lines",
        "diff_max_value_chars",
        "diff_flag_keys",
        "diff_samples",
    }
    assert all(s.doc for s in DiffConfig.specs())
    assert DiffConfig(None).flag_keys == DEFAULT_FLAG_KEYS


def test_the_closure_module_starts_before_the_diff_module_that_may_use_it():
    engine = (
        standard(settings=SettingsApi(sources=[EnvSource(environ={})]))
        .use(DiffApi())
        .use(ClosureApi())
        .use(NixApi())
    )
    order = engine.wire().order
    assert order.index("nixstudio.closure") < order.index("nixstudio.diff")
    assert order.index("nixstudio.nix") < order.index("nixstudio.diff")


def test_health_reports_what_it_can_do():
    async def body(svc, engine):
        return (await engine.health()).components["nixstudio.diff"]

    health = scenario(body, with_nix=False)
    assert health.status.value == "ok" and dict(health.data) == {
        "nix": False,
        "samples": 2,
        "closures": True,
    }


def test_it_works_on_its_own_with_no_other_extension():
    service = DiffApi(SimpleNamespace()).service

    async def body():
        return (await service.derivations(A, B)).summary.compared

    assert asyncio.run(body()) == 4
    assert service.status().samples == sample_names()
