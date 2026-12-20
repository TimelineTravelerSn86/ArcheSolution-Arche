"""The closure and diff API through real FastAPI. Skipped unless fastapi and httpx are installed
(``uv sync`` installs them). Nothing here needs nix: samples and pasted data are used."""

import json

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

from arche.settings import EnvSource, SettingsApi
from nixstudio.app import build_engine, create_app
from nixstudio.closure import sample_json
from nixstudio.diff import derivation_json


def make_app(env=None):
    environ = {
        "ARCHE_LOG_CONSOLE": "false",
        "ARCHE_RUNNER_MODE": "simulated",
        "ARCHE_DB_PATH": ":memory:",
        "ARCHE_AUTH_MODE": "open",  # these tests are about the API, not sign-in
        "ARCHE_NIX_COMMAND": "no-such-nix-anywhere",  # the same result on every machine
        **(env or {}),
    }
    engine = build_engine(SettingsApi(sources=[EnvSource(environ=environ)]))
    return create_app(engine)


def analyze(client, **body):
    response = client.post("/api/closures", json=body)
    assert response.status_code == 201, response.text
    return response.json()


# -- the document and /health -------------------------------------------------------------
def test_the_openapi_document_lists_every_closure_and_diff_route():
    with TestClient(make_app()) as client:
        paths = client.get("/openapi.json").json()["paths"]
    assert {
        "/api/closures",
        "/api/closures/status",
        "/api/closures/{closure_id}/nodes/{node}",
        "/api/closures/{closure_id}/mermaid",
        "/api/closures/{closure_id}/weights",
        "/api/diff/status",
        "/api/diff/derivations",
        "/api/diff/closures",
    } <= set(paths)


def test_health_includes_nix_closure_and_diff():
    with TestClient(make_app()) as client:
        components = client.get("/health").json()["components"]
    assert components["nixstudio.nix"]["data"]["available"] is False
    assert components["nixstudio.closure"]["data"]["samples"] == 3
    assert components["nixstudio.diff"]["status"] == "ok"


# -- closures -----------------------------------------------------------------------------
def test_a_sample_is_analysed_and_then_explored_by_its_id():
    with TestClient(make_app()) as client:
        out = analyze(client, path="sample:python")
        assert out["path_count"] == 19 and out["complete"] is True and len(out["nodes"]) == 19
        assert out["nodes"][0]["closure_size"] == out["total_size"]
        base = f"/api/closures/{out['id']}"
        detail = client.get(f"{base}/nodes/glibc").json()
        assert [n["name"] for n in detail["why"]] == ["python3-3.12.1", "glibc-2.38-27"]
        mermaid = client.get(f"{base}/mermaid", params={"direction": "LR", "limit": 5})
        assert mermaid.status_code == 200 and mermaid.headers["content-type"].startswith(
            "text/plain"
        )
        assert mermaid.text.startswith("graph LR\n") and "5 of 19 packages" in mermaid.text
        weights = client.get(f"{base}/weights", params={"top": 3, "by": "pname"}).json()
        assert weights["items"][0]["key"] == "python3" and weights["other"]["count"] > 0


def test_pasted_data_works_as_text_and_as_a_json_object():
    with TestClient(make_app()) as client:
        as_text = analyze(client, data=sample_json("hello"))
        as_object = analyze(client, data=json.loads(sample_json("hello")))
        assert as_text["id"] == as_object["id"] and as_text["path_count"] == 5
        narrowed = analyze(client, data=sample_json("python"), root="sqlite", edges="all")
        assert (
            narrowed["path_count"] == 8
            and narrowed["id"] != analyze(client, data=sample_json("python"))["id"]
        )


def test_the_edges_parameter_chooses_which_links_are_sent():
    with TestClient(make_app()) as client:
        counts = {
            w: len(analyze(client, path="sample:python", edges=w)["edges"])
            for w in ("reduced", "all", "none")
        }
    assert counts == {"reduced": 28, "all": 40, "none": 0}


def test_bad_requests_get_the_right_status_and_a_useful_message():
    with TestClient(make_app()) as client:
        assert (
            client.post(
                "/api/closures", json={"edges": "bogus", "path": "sample:hello"}
            ).status_code
            == 422
        )
        bad = client.post("/api/closures", json={"data": "{"})
        assert bad.status_code == 422 and "not valid JSON" in bad.json()["detail"]
        assert client.post("/api/closures", json={}).status_code == 422
        unknown = client.post("/api/closures", json={"path": "sample:hello", "root": "nothing"})
        assert unknown.status_code == 404 and "no package" in unknown.json()["detail"]
        nix_less = client.post(
            "/api/closures", json={"path": "/nix/store/mfi6v7rpzm8s0ikbab2r6pdh04qnsxsb-x"}
        )
        assert nix_less.status_code == 503 and "paste the output" in nix_less.json()["detail"]
        out = analyze(client, path="sample:hello")
        base = f"/api/closures/{out['id']}"
        assert client.get(f"{base}/mermaid", params={"direction": "UP"}).status_code == 422
        assert client.get(f"{base}/mermaid", params={"limit": 0}).status_code == 422
        assert client.get(f"{base}/weights", params={"by": "vibes"}).status_code == 422
        assert client.get(f"{base}/nodes/nothing").status_code == 404
        assert client.get("/api/closures/not-an-id/weights").status_code == 404


def test_configured_limits_answer_413_and_switched_off_samples_403():
    with TestClient(make_app({"ARCHE_CLOSURE_MAX_PATHS": "3"})) as client:
        assert client.post("/api/closures", json={"path": "sample:python"}).status_code == 413
    with TestClient(make_app({"ARCHE_CLOSURE_SAMPLES": "false"})) as client:
        assert client.post("/api/closures", json={"path": "sample:hello"}).status_code == 403
        assert client.get("/api/closures/status").json()["samples"] == []


def test_the_status_route_says_what_can_be_read_here():
    with TestClient(make_app()) as client:
        status = client.get("/api/closures/status").json()
    assert status == {
        "nix_available": False,
        "installables_allowed": False,
        "samples": ["hello", "hello-patched", "python"],
        "cached": 0,
    }


# -- diffs --------------------------------------------------------------------------------
def test_two_derivations_are_compared_with_a_summary_and_colour_ready_hunks():
    with TestClient(make_app()) as client:
        out = client.post(
            "/api/diff/derivations",
            json={"a": {"path": "sample:hello"}, "b": {"path": "sample:hello-patched"}},
        ).json()
    assert out["summary"]["upgraded"] == [{"pname": "glibc", "from": "2.38-27", "to": "2.39-5"}]
    cflags = next(c for c in out["root"]["env"] if c["key"] == "CFLAGS")
    assert cflags["category"] == "flags" and cflags["diff"]["ops"][-1] == {
        "op": "insert",
        "text": " -fstack-protector-strong -D_FORTIFY_SOURCE=2",
    }
    glibc = next(i for i in out["root"]["inputs"] if i["pname"] == "glibc")
    assert glibc["kind"] == "upgraded" and glibc["diff"]["a"]["name"] == "glibc-2.38-27"


def test_the_diff_takes_pasted_documents_and_options():
    with TestClient(make_app()) as client:
        body = {
            "a": {"data": derivation_json("hello")},
            "b": {"data": json.loads(derivation_json("hello-patched"))},
            "recursive": False,
        }
        assert client.post("/api/diff/derivations", json=body).json()["summary"]["compared"] == 1
        shallow = {
            "a": {"path": "sample:hello"},
            "b": {"path": "sample:hello-patched"},
            "max_depth": 1,
        }
        assert (
            client.post("/api/diff/derivations", json=shallow).json()["summary"]["stopped_early"]
            is True
        )


def test_bad_diff_requests_get_the_right_status():
    both = {**json.loads(derivation_json("hello")), **json.loads(derivation_json("hello-patched"))}
    with TestClient(make_app()) as client:
        post = lambda body: client.post("/api/diff/derivations", json=body)
        assert (
            post({"a": {"path": "sample:hello"}, "b": {"path": "sample:nope"}}).status_code == 422
        )
        assert (
            post(
                {"a": {"path": "sample:hello"}, "b": {"path": "sample:hello"}, "max_depth": 0}
            ).status_code
            == 422
        )
        assert post({"a": {"path": "sample:hello"}}).status_code == 422
        several = post({"a": {"data": both}, "b": {"path": "sample:hello"}})
        assert several.status_code == 422 and "top-level derivations" in several.json()["detail"]
        assert post({"a": {"data": "{"}, "b": {"path": "sample:hello"}}).status_code == 422
        assert (
            client.post(
                "/api/diff/derivations",
                json={"a": {"path": "/nix/store/x"}, "b": {"path": "sample:hello"}},
            ).status_code
            == 503
        )


def test_two_closures_are_compared_and_the_status_lists_the_samples():
    with TestClient(make_app()) as client:
        out = client.post(
            "/api/diff/closures",
            json={"a": {"path": "sample:hello"}, "b": {"data": sample_json("hello-patched")}},
        ).json()
        assert out["counts"] == {
            "added": 1,
            "removed": 0,
            "changed": 1,
            "rebuilt": 1,
            "unchanged": 3,
        }
        assert out["delta"] == 1_951_304
        assert client.get("/api/diff/status").json() == {
            "nix_available": False,
            "samples": ["hello", "hello-patched"],
        }
