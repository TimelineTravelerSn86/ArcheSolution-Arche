"""The closure and diff routes' own logic, run against stand-ins for FastAPI and pydantic.

(The real FastAPI is exercised by test_app_fastapi_closures.py, which needs it installed.)
"""

import asyncio
import inspect
import json

import pytest
from fastapi_stubs import stubbed

from arche.engine.presets import standard
from arche.settings import EnvSource, SettingsApi
from nixstudio.closure import (
    ClosureApi,
    ClosureNotFoundError,
    InvalidClosureDataError,
    NodeNotFoundError,
    sample_json,
)
from nixstudio.diff import DerivationNotFoundError, DiffApi, derivation_json
from nixstudio.nix import NixApi


def served(body):
    """Run ``body(api, call)`` with the routes imported against stand-ins and a real engine."""

    def test():
        with stubbed() as api:
            environ = {"ARCHE_LOG_CONSOLE": "false"}
            engine = standard(settings=SettingsApi(sources=[EnvSource(environ=environ)]))
            engine.use(NixApi()).use(ClosureApi()).use(DiffApi())

            async def main():
                async with engine:
                    from nixstudio.closure import ClosureProtocol
                    from nixstudio.diff import DiffProtocol

                    services = {
                        "closures": engine.get(ClosureProtocol),
                        "diff": engine.get(DiffProtocol),
                    }

                    async def call(module, method, path, **arguments):
                        router = getattr(api, f"{module}_routes").router
                        function, _ = router.routes[(method, path)]
                        wanted = inspect.signature(function).parameters
                        given = {
                            "service": services["closures" if module == "closure" else "diff"],
                            **arguments,
                        }
                        return await function(**{k: v for k, v in given.items() if k in wanted})

                    return await body(api, call)

            return asyncio.run(main())

    test.__name__, test.__doc__ = body.__name__, body.__doc__
    return test


# -- the route table ----------------------------------------------------------------------
@served
async def test_the_closure_and_diff_route_tables_are_exactly_these(api, call):
    def table(router):
        return {key: options.get("status_code", 200) for key, (_, options) in router.routes.items()}

    assert table(api.closure_routes.router) == {
        ("GET", "/closures/status"): 200,
        ("POST", "/closures"): 201,
        ("GET", "/closures/{closure_id}/nodes/{node}"): 200,
        ("GET", "/closures/{closure_id}/mermaid"): 200,
        ("GET", "/closures/{closure_id}/weights"): 200,
    }
    assert table(api.diff_routes.router) == {
        ("GET", "/diff/status"): 200,
        ("POST", "/diff/derivations"): 200,
        ("POST", "/diff/closures"): 200,
    }
    for router in (api.closure_routes.router, api.diff_routes.router):
        assert all(options.get("summary") for _, options in router.routes.values())


# -- closures -----------------------------------------------------------------------------
async def analyze(api, call, **body):
    return await call("closure", "POST", "/closures", body=api.schemas.AnalyzeIn(**body))


@served
async def test_analysing_a_sample_gives_nodes_edges_layers_weights_and_an_id(api, call):
    out = await analyze(api, call, path="sample:python")
    assert out["id"] and out["complete"] is True and out["path_count"] == 19
    assert out["total_size"] == 153_525_568 or out["total_size"] > 100_000_000
    assert len(out["nodes"]) == 19 and out["roots"] == [out["layers"][0][0]]
    in_layer_order = [i for layer in out["layers"] for i in layer]
    assert [n["id"] for n in out["nodes"]] == in_layer_order
    assert {
        "id",
        "path",
        "hash",
        "name",
        "pname",
        "version",
        "size",
        "closure_size",
        "closure_count",
        "references",
        "referrers",
        "depth",
        "in_cycle",
    } == set(out["nodes"][0])
    assert out["nodes"][0]["closure_size"] == out["total_size"]
    assert out["weights"]["items"][0]["name"] == "python3-3.12.1" and out["warnings"] == []
    json.dumps(out)


@served
async def test_the_edges_sent_are_reduced_all_or_none(api, call):
    counts = {}
    for which in ("reduced", "all", "none"):
        out = await analyze(api, call, path="sample:python", edges=which)
        counts[which] = len(out["edges"])
        assert out["edge_count"] == 40
    assert counts == {"reduced": 28, "all": 40, "none": 0}


@served
async def test_pasted_data_and_a_root_are_accepted(api, call):
    out = await analyze(api, call, data=sample_json("python"), root="sqlite")
    # sqlite, glibc and its three, readline, ncurses, zlib
    assert out["path_count"] == 8 and out["nodes"][0]["name"] == "sqlite-3.43.2"
    parsed = await analyze(api, call, data=json.loads(sample_json("hello")))
    assert parsed["path_count"] == 5


@served
async def test_a_closure_missing_its_dependencies_is_reported_incomplete(api, call):
    only_the_root = dict(list(json.loads(sample_json("hello")).items())[:1])  # not --recursive
    out = await analyze(api, call, data=only_the_root)
    assert out["complete"] is False and out["path_count"] == 1
    assert out["warnings"] and "incomplete" in out["warnings"][0]
    assert (await analyze(api, call, path="sample:hello"))["complete"] is True


@served
async def test_a_bad_request_raises_the_domain_error_the_app_turns_into_a_status(api, call):
    with pytest.raises(InvalidClosureDataError):
        await analyze(api, call, data="{")
    with pytest.raises(NodeNotFoundError):
        await analyze(api, call, path="sample:hello", root="nothing")


@served
async def test_a_package_is_inspected_by_the_id_the_analysis_returned(api, call):
    out = await analyze(api, call, path="sample:python")
    detail = await call(
        "closure", "GET", "/closures/{closure_id}/nodes/{node}", closure_id=out["id"], node="glibc"
    )
    assert detail["node"]["name"] == "glibc-2.38-27" and len(detail["referrers"]) == 14
    assert [n["name"] for n in detail["why"]] == ["python3-3.12.1", "glibc-2.38-27"]
    assert detail["deriver"].endswith("glibc-2.38-27.drv") and detail["missing"] == []
    with pytest.raises(NodeNotFoundError):
        await call(
            "closure",
            "GET",
            "/closures/{closure_id}/nodes/{node}",
            closure_id=out["id"],
            node="zzz",
        )


@served
async def test_mermaid_comes_back_as_plain_text_with_the_options_applied(api, call):
    out = await analyze(api, call, path="sample:hello")
    path = "/closures/{closure_id}/mermaid"
    response = await call(
        "closure",
        "GET",
        path,
        closure_id=out["id"],
        direction="LR",
        limit=None,
        reduce=True,
        highlight="libunistring",
    )
    assert response.media_type == "text/plain; charset=utf-8" and response.content.startswith(
        "graph LR\n"
    )
    assert "onpath" in response.content and "5 packages" in response.content
    cut = await call(
        "closure",
        "GET",
        path,
        closure_id=out["id"],
        direction="TD",
        limit=2,
        reduce=False,
        highlight=None,
    )
    assert "2 of 5 packages" in cut.content
    with pytest.raises(InvalidClosureDataError):
        await call(
            "closure",
            "GET",
            path,
            closure_id=out["id"],
            direction="UP",
            limit=None,
            reduce=True,
            highlight=None,
        )


@served
async def test_weights_can_be_limited_and_grouped_by_name(api, call):
    out = await analyze(api, call, path="sample:python")
    path = "/closures/{closure_id}/weights"
    top = await call("closure", "GET", path, closure_id=out["id"], top=3, by="package")
    assert [i["name"] for i in top["items"]] == [
        "python3-3.12.1",
        "glibc-2.38-27",
        "openssl-3.0.12",
    ] and top["other"]["count"] == 16
    grouped = await call("closure", "GET", path, closure_id=out["id"], top=None, by="pname")
    assert grouped["items"][0]["key"] == "python3"


@served
async def test_an_id_that_expired_or_never_existed_is_a_not_found_error(api, call):
    for method, path, arguments in (
        ("GET", "/closures/{closure_id}/nodes/{node}", {"node": "x"}),
        ("GET", "/closures/{closure_id}/weights", {"top": None, "by": "package"}),
        (
            "GET",
            "/closures/{closure_id}/mermaid",
            {"direction": "TD", "limit": None, "reduce": True, "highlight": None},
        ),
    ):
        with pytest.raises(ClosureNotFoundError):
            await call("closure", method, path, closure_id="gone", **arguments)


@served
async def test_the_status_says_what_can_be_read_here(api, call):
    status = await call("closure", "GET", "/closures/status")
    assert status["samples"] == ["hello", "hello-patched", "python"] and "nix_available" in status


# -- diffs --------------------------------------------------------------------------------
def source(api, **kw):
    return api.schemas.SourceIn(**kw)


@served
async def test_two_derivations_are_compared_into_a_summary_and_a_tree(api, call):
    body = api.schemas.DerivationDiffIn(
        a=source(api, path="sample:hello"), b=source(api, path="sample:hello-patched")
    )
    out = await call("diff", "POST", "/diff/derivations", body=body)
    assert set(out) == {"root", "summary", "warnings"}
    assert out["summary"]["upgraded"] == [{"pname": "glibc", "from": "2.38-27", "to": "2.39-5"}]
    assert out["summary"]["added"] == ["libseccomp-2.5.5"] and out["root"]["identical"] is False
    assert [c["key"] for c in out["root"]["env"] if c["category"] == "flags"] == [
        "CFLAGS",
        "configureFlags",
    ]
    json.dumps(out)


@served
async def test_the_diff_takes_pasted_data_a_depth_and_a_choice_of_root(api, call):
    a, b = (json.loads(derivation_json(n)) for n in ("hello", "hello-patched"))
    body = api.schemas.DerivationDiffIn(
        a=source(api, data=a), b=source(api, data=b), recursive=False
    )
    out = await call("diff", "POST", "/diff/derivations", body=body)
    assert out["summary"]["compared"] == 1
    both = api.schemas.SourceIn(data={**a, **b})
    with pytest.raises(DerivationNotFoundError):
        await call(
            "diff", "POST", "/diff/derivations", body=api.schemas.DerivationDiffIn(a=both, b=both)
        )
    shallow = api.schemas.DerivationDiffIn(
        a=source(api, path="sample:hello"), b=source(api, path="sample:hello-patched"), max_depth=1
    )
    assert (await call("diff", "POST", "/diff/derivations", body=shallow))["summary"][
        "stopped_early"
    ] is True


@served
async def test_two_closures_are_compared(api, call):
    body = api.schemas.ClosureDiffIn(
        a=source(api, path="sample:hello"), b=source(api, data=sample_json("hello-patched"))
    )
    out = await call("diff", "POST", "/diff/closures", body=body)
    assert out["counts"] == {"added": 1, "removed": 0, "changed": 1, "rebuilt": 1, "unchanged": 3}
    assert out["delta"] == 1_951_304 and out["changes"][0]["pname"] == "glibc"


@served
async def test_the_diff_status_lists_the_samples(api, call):
    assert (await call("diff", "GET", "/diff/status"))["samples"] == ["hello", "hello-patched"]


# -- the request bodies -------------------------------------------------------------------
@served
async def test_a_source_becomes_the_domain_spec_and_the_defaults_are_sensible(api, call):
    spec = api.schemas.SourceIn(data="[]", path="p").to_spec()
    assert (spec.json, spec.path) == ("[]", "p")
    empty = api.schemas.SourceIn()
    assert (empty.data, empty.path) == (None, None)
    analyze_defaults = api.schemas.AnalyzeIn()
    assert (analyze_defaults.root, analyze_defaults.edges) == (None, "reduced")
    diff_defaults = api.schemas.DerivationDiffIn(a=empty, b=empty)
    assert (diff_defaults.recursive, diff_defaults.max_depth, diff_defaults.root_a) == (
        True,
        None,
        None,
    )
