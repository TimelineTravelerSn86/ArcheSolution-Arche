"""The closure service on the real stack (settings, logging, pool, nix) with a stand-in nix."""

import asyncio
import os
import shutil
import stat
from types import SimpleNamespace

import pytest

from arche.engine.presets import standard
from arche.pool import PoolProtocol
from arche.pool.errors import PoolFullError
from arche.settings import EnvSource, SettingsApi
from nixstudio.closure import (
    ClosureApi,
    ClosureConfig,
    ClosureNotFoundError,
    ClosureProtocol,
    ClosureSettings,
    ClosureTooLargeError,
    ClosureUnavailableError,
    InvalidClosureDataError,
    NodeNotFoundError,
    SourceNotAllowedError,
    SourceSpec,
    sample_json,
    sample_names,
)
from nixstudio.nix import NixApi, NixCommandError, NixTargetNotAllowedError

HASH = "mfi6v7rpzm8s0ikbab2r6pdh04qnsxsb"
STORE_PATH = f"/nix/store/{HASH}-hello-2.12.1"
needs_bash = pytest.mark.skipif(shutil.which("bash") is None, reason="bash is not installed")

SCRIPT = """#!/usr/bin/env bash
printf '%s\\n' "$@" >> "{log}"
case "$*" in
  *--version*) echo "nix (Nix) 2.24.9" ;;
  *broken*) echo "error: path '/nix/store/broken' is not valid" >&2; exit 1 ;;
  *garbage*) echo "this is not json" ;;
  *path-info*) cat "{payload}" ;;
esac
"""


def install_nix(tmp_path, monkeypatch, payload=None):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log, data = tmp_path / "calls.log", tmp_path / "payload.json"
    data.write_text(payload if payload is not None else sample_json("hello"))
    script = bin_dir / "nix"
    script.write_text(SCRIPT.format(log=log, payload=data))
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return log


def scenario(body, env=None, with_nix=True):
    environ = {"ARCHE_LOG_CONSOLE": "false", **(env or {})}
    if not with_nix:
        environ["ARCHE_NIX_COMMAND"] = "no-such-nix-anywhere"
    settings_api = SettingsApi(sources=[EnvSource(environ=environ)])
    engine = standard(settings=settings_api).use(NixApi()).use(ClosureApi())

    async def main():
        async with engine:
            return await body(engine.get(ClosureProtocol), engine)

    return asyncio.run(main())


HELLO = SourceSpec(path="sample:hello")


# -- pasted data --------------------------------------------------------------------------
def test_pasted_json_text_or_parsed_json_is_analysed_the_same():
    async def body(svc, engine):
        from_text = await svc.analyze(SourceSpec(json=sample_json("hello")))
        import json

        from_object = await svc.analyze(SourceSpec(json=json.loads(sample_json("hello"))))
        return from_text, from_object

    text, parsed = scenario(body)
    assert text is parsed  # same content, same cached analysis
    assert len(text) == 5 and text.id == text.closure.fingerprint


def test_json_wins_when_both_json_and_a_path_are_given():
    async def body(svc, engine):
        return await svc.analyze(SourceSpec(json=sample_json("python"), path="sample:hello"))

    assert len(scenario(body)) == 19


def test_nothing_to_read_is_refused():
    async def body(svc, engine):
        with pytest.raises(InvalidClosureDataError, match="`json`, or a `path`"):
            await svc.analyze(SourceSpec())
        with pytest.raises(InvalidClosureDataError, match="path is empty"):
            await svc.analyze(SourceSpec(path="   "))

    scenario(body)


def test_bad_data_and_too_much_data_are_refused():
    async def body(svc, engine):
        with pytest.raises(InvalidClosureDataError, match="not valid JSON"):
            await svc.analyze(SourceSpec(json="{"))
        with pytest.raises(ClosureTooLargeError, match="bytes; the limit is 200"):
            await svc.analyze(SourceSpec(json=sample_json("hello")))
        with pytest.raises(ClosureTooLargeError, match="3 store paths"):
            await svc.analyze(SourceSpec(json=_first_paths(3)))

    scenario(body, {"ARCHE_CLOSURE_MAX_INPUT_BYTES": "200", "ARCHE_CLOSURE_MAX_PATHS": "2"})


def _first_paths(count):
    import json

    return dict(list(json.loads(sample_json("hello")).items())[:count])


# -- samples ------------------------------------------------------------------------------
def test_samples_need_no_nix_at_all():
    async def body(svc, engine):
        results = {
            name: await svc.analyze(SourceSpec(path=f"sample:{name}")) for name in sample_names()
        }
        return {name: len(a) for name, a in results.items()}

    assert scenario(body, with_nix=False) == {"hello": 5, "hello-patched": 6, "python": 19}


def test_an_unknown_sample_names_the_ones_that_exist():
    async def body(svc, engine):
        with pytest.raises(
            InvalidClosureDataError, match="no sample 'nope'.*hello, hello-patched, python"
        ):
            await svc.analyze(SourceSpec(path="sample:nope"))

    scenario(body)


def test_samples_can_be_switched_off():
    async def body(svc, engine):
        with pytest.raises(SourceNotAllowedError, match="switched off"):
            await svc.analyze(HELLO)
        assert svc.status().samples == ()

    scenario(body, {"ARCHE_CLOSURE_SAMPLES": "false"})


# -- asking nix ---------------------------------------------------------------------------
def test_without_nix_a_path_gets_a_helpful_refusal():
    async def body(svc, engine):
        with pytest.raises(ClosureUnavailableError, match="paste the output of `nix path-info"):
            await svc.analyze(SourceSpec(path=STORE_PATH))

    scenario(body, with_nix=False)


@needs_bash
def test_a_store_path_is_asked_of_nix_with_the_recursive_json_flags(tmp_path, monkeypatch):
    log = install_nix(tmp_path, monkeypatch)

    async def body(svc, engine):
        return await svc.analyze(SourceSpec(path=f"  {STORE_PATH}/bin/hello  "))

    analysis = scenario(body)
    assert len(analysis) == 5
    assert log.read_text().splitlines()[-6:] == [
        "--extra-experimental-features",
        "nix-command",
        "path-info",
        "--recursive",
        "--json",
        STORE_PATH,
    ]


@needs_bash
def test_nix_s_refusal_and_nonsense_surface_as_clear_errors(tmp_path, monkeypatch):
    install_nix(tmp_path, monkeypatch)

    async def body(svc, engine):
        with pytest.raises(NixCommandError, match="is not valid"):
            await svc.analyze(SourceSpec(path=f"/nix/store/{HASH}-broken"))
        with pytest.raises(InvalidClosureDataError, match="not valid JSON"):
            await svc.analyze(SourceSpec(path=f"/nix/store/{HASH}-garbage"))

    scenario(body)


@needs_bash
def test_what_may_be_asked_about_is_decided_before_nix_is_run(tmp_path, monkeypatch):
    log = install_nix(tmp_path, monkeypatch)

    async def body(svc, engine):
        for target in ("nixpkgs#hello", "-v", "/etc/passwd", "./result"):
            with pytest.raises(NixTargetNotAllowedError):
                await svc.analyze(SourceSpec(path=target))
        assert svc.status().installables_allowed is False

    scenario(body)
    assert not log.exists() or "path-info" not in log.read_text()  # nix was never asked


@needs_bash
def test_installables_can_be_enabled_and_are_then_passed_through(tmp_path, monkeypatch):
    log = install_nix(tmp_path, monkeypatch)

    async def body(svc, engine):
        assert svc.status().installables_allowed
        return await svc.analyze(SourceSpec(path="nixpkgs#hello"))

    assert len(scenario(body, {"ARCHE_NIX_ALLOW_INSTALLABLES": "true"})) == 5
    assert log.read_text().splitlines()[-1] == "nixpkgs#hello"


# -- analysis, ids and the cache ----------------------------------------------------------
def test_an_analysis_is_kept_and_found_again_by_its_id():
    async def body(svc, engine):
        analysis = await svc.analyze(HELLO)
        assert await svc.analysis(analysis.id) is analysis
        assert svc.status().cached == 1
        with pytest.raises(ClosureNotFoundError, match="expired or never existed"):
            await svc.analysis("nope")

    scenario(body)


def test_a_root_makes_a_separate_analysis_with_its_own_id():
    async def body(svc, engine):
        whole = await svc.analyze(HELLO)
        part = await svc.analyze(HELLO, root="libidn2")
        assert part.id.startswith(whole.id + ".") and part.id != whole.id
        assert (len(whole), len(part)) == (5, 2)
        assert await svc.analyze(HELLO, root="libidn2-2.3.4") is part
        with pytest.raises(NodeNotFoundError):
            await svc.analyze(HELLO, root="nothing")

    scenario(body)


def test_with_a_cache_size_of_zero_nothing_is_kept():
    async def body(svc, engine):
        first = await svc.analyze(HELLO)
        assert await svc.analyze(HELLO) is not first
        with pytest.raises(ClosureNotFoundError):
            await svc.analysis(first.id)

    scenario(body, {"ARCHE_CLOSURE_CACHE_SIZE": "0"})


def test_the_layout_effort_comes_from_the_settings():
    async def body(svc, engine):
        return (await svc.analyze(SourceSpec(path="sample:python"))).crossings()

    assert scenario(body, {"ARCHE_CLOSURE_LAYOUT_SWEEPS": "0"}) >= scenario(
        body, {"ARCHE_CLOSURE_LAYOUT_SWEEPS": "6"}
    )


def test_many_requests_at_once_share_one_result():
    async def body(svc, engine):
        results = await asyncio.gather(
            *(svc.analyze(SourceSpec(path="sample:python")) for _ in range(6))
        )
        return {a.id for a in results}

    assert len(scenario(body)) == 1


# -- the views ----------------------------------------------------------------------------
def test_a_package_can_be_inspected_drawn_and_weighed_by_id():
    async def body(svc, engine):
        a = await svc.analyze(SourceSpec(path="sample:python"))
        detail = await svc.inspect(a.id, "glibc")
        text = await svc.mermaid(a.id, direction="LR", limit=4, highlight="glibc")
        weights = await svc.weights(a.id, top=2)
        return detail, text, weights

    detail, text, weights = scenario(body)
    assert detail.node.name == "glibc-2.38-27" and [n.name for n in detail.why] == [
        "python3-3.12.1",
        "glibc-2.38-27",
    ]
    assert text.startswith("graph LR\n") and "glibc 2.38-27" in text
    assert [i.name for i in weights.items] == [
        "python3-3.12.1",
        "glibc-2.38-27",
    ] and weights.other.count == 17


def test_the_views_of_an_unknown_id_say_to_analyse_again():
    async def body(svc, engine):
        for call in (svc.inspect("x", "y"), svc.mermaid("x"), svc.weights("x")):
            with pytest.raises(ClosureNotFoundError):
                await call

    scenario(body)


def test_mermaid_defaults_to_the_configured_limit_and_cannot_be_asked_for_more_than_a_thousand():
    async def body(svc, engine):
        a = await svc.analyze(SourceSpec(path="sample:python"))
        small = await svc.mermaid(a.id)
        huge = await svc.mermaid(a.id, limit=10**9)
        return small.count('["'), huge.count('["')

    assert scenario(body, {"ARCHE_CLOSURE_MERMAID_LIMIT": "3"}) == (3, 19)


def test_bad_view_arguments_are_refused_as_invalid_data():
    async def body(svc, engine):
        a = await svc.analyze(HELLO)
        with pytest.raises(InvalidClosureDataError, match="direction must be one of"):
            await svc.mermaid(a.id, direction="sideways")
        with pytest.raises(InvalidClosureDataError, match="package or pname"):
            await svc.weights(a.id, by="vibes")
        with pytest.raises(NodeNotFoundError):
            await svc.inspect(a.id, "nothing")

    scenario(body)


def test_the_weight_list_length_comes_from_the_settings_unless_given():
    async def body(svc, engine):
        a = await svc.analyze(SourceSpec(path="sample:python"))
        return len((await svc.weights(a.id)).items), len((await svc.weights(a.id, top=7)).items)

    assert scenario(body, {"ARCHE_CLOSURE_WEIGHTS_TOP": "4"}) == (4, 7)


# -- the pool -----------------------------------------------------------------------------
def test_analysis_goes_through_the_pool_and_a_full_pool_is_a_clean_refusal():
    async def body(svc, engine):
        pool = engine.get(PoolProtocol)
        before = pool.stats().submitted
        await svc.analyze(HELLO)
        used = pool.stats().submitted - before

        class Full:
            closed = False

            def with_options(self, **options):
                return self

            async def run(self, fn, *a, **k):
                raise PoolFullError("thread", 4)

        svc.use_pool(Full())
        with pytest.raises(ClosureUnavailableError, match="pool is full"):
            await svc.analyze(SourceSpec(path="sample:python"))
        return used

    assert scenario(body) >= 2  # reading and analysing


# -- the engine ---------------------------------------------------------------------------
def test_the_module_declares_everything_optional_and_reserves_eight_settings():
    spec = ClosureApi.spec
    assert spec.provides == (ClosureProtocol,) and spec.requires == ()
    assert {p.__name__ for p in spec.optional} == {
        "ClosureSettings",
        "LoggerProtocol",
        "NixProtocol",
        "PoolProtocol",
    }
    assert ClosureApi.sections == ((ClosureConfig, ClosureSettings),)
    keys = {s.key for s in ClosureConfig.specs()}
    assert keys == {
        "closure_max_paths",
        "closure_max_input_bytes",
        "closure_samples",
        "closure_cache_size",
        "closure_cache_ttl",
        "closure_layout_sweeps",
        "closure_mermaid_limit",
        "closure_weights_top",
    }
    assert all(s.doc for s in ClosureConfig.specs())


def test_it_works_without_the_nix_extension_or_a_pool_in_the_engine():
    api = ClosureApi(SimpleNamespace())
    service = api.service

    async def body():
        return len(await service.analyze(HELLO))

    assert asyncio.run(body()) == 5
    assert service.status().nix_available is False


def test_health_reports_what_it_can_do():
    async def body(svc, engine):
        await svc.analyze(HELLO)
        return (await engine.health()).components["nixstudio.closure"]

    health = scenario(body, with_nix=False)
    assert health.status.value == "ok"
    assert dict(health.data) == {"nix": False, "samples": 3, "cached": 1, "installables": False}


def test_nix_starts_before_the_closure_module_that_may_use_it():
    engine = (
        standard(settings=SettingsApi(sources=[EnvSource(environ={})]))
        .use(ClosureApi())
        .use(NixApi())
    )
    order = engine.wire().order
    assert order.index("nixstudio.nix") < order.index("nixstudio.closure")
