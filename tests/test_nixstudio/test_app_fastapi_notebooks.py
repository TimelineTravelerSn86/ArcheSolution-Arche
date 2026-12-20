"""The notebook API through real FastAPI. Skipped unless fastapi and httpx are installed
(``uv sync`` installs them: fastapi comes with the ``api`` extra, httpx with the dev group)."""

import json

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

from arche.settings import EnvSource, SettingsApi
from nixstudio.app import build_engine, create_app


def make_app(env=None):
    environ = {
        "ARCHE_LOG_CONSOLE": "false",
        "ARCHE_RUNNER_MODE": "simulated",
        "ARCHE_DB_PATH": ":memory:",
        "ARCHE_AUTH_MODE": "open",  # these tests are about the API, not sign-in
        **(env or {}),
    }
    engine = build_engine(SettingsApi(sources=[EnvSource(environ=environ)]))
    return create_app(engine), engine


def create(client, **body):
    response = client.post("/api/notebooks", json=body)
    assert response.status_code == 201, response.text
    return response.json()


# -- the document -------------------------------------------------------------------------
def test_the_openapi_document_lists_every_notebook_route():
    app, _ = make_app()
    with TestClient(app) as client:
        paths = client.get("/openapi.json").json()["paths"]
    assert {
        "/api/notebooks",
        "/api/notebooks/import",
        "/api/notebooks/import/raw",
        "/api/notebooks/{notebook_id}",
        "/api/notebooks/{notebook_id}/duplicate",
        "/api/notebooks/{notebook_id}/export",
        "/api/notebooks/{notebook_id}/outputs",
        "/api/notebooks/{notebook_id}/cells",
        "/api/notebooks/{notebook_id}/cells/{cell_id}",
        "/api/notebooks/{notebook_id}/cells/{cell_id}/move",
        "/api/notebooks/{notebook_id}/cells/{cell_id}/run",
        "/api/notebooks/{notebook_id}/cells/{cell_id}/outputs",
        "/api/tags",
        "/api/search",
        "/api/formats",
    } <= set(paths)


def test_health_includes_the_database_and_the_notebooks():
    app, _ = make_app()
    with TestClient(app) as client:
        components = client.get("/health").json()["components"]
    assert components["arche.ext.database"]["status"] == "ok"
    assert components["nixstudio.notebooks"]["data"]["can_run"] is True


# -- the life of a notebook ---------------------------------------------------------------
def test_create_read_list_rename_and_delete():
    app, _ = make_app()
    with TestClient(app) as client:
        made = create(
            client, title="First", tags=["Nix"], cells=[{"kind": "nix", "source": "1 + 1"}]
        )
        assert (made["title"], made["tags"], made["revision"]) == ("First", ["nix"], 1)
        nid = made["id"]
        assert client.get(f"/api/notebooks/{nid}").json()["cells"][0]["source"] == "1 + 1"
        listing = client.get("/api/notebooks", params={"tag": "nix"}).json()
        assert listing["total"] == 1 and listing["items"][0]["cell_count"] == 1
        renamed = client.patch(f"/api/notebooks/{nid}", json={"title": "Renamed", "revision": 1})
        assert renamed.status_code == 200 and renamed.json()["revision"] == 2
        deleted = client.delete(f"/api/notebooks/{nid}")
        assert deleted.status_code == 204 and deleted.content == b""
        missing = client.get(f"/api/notebooks/{nid}")
        assert missing.status_code == 404 and "no notebook" in missing.json()["detail"]


def test_a_new_notebook_without_a_body_field_gets_defaults():
    app, _ = make_app()
    with TestClient(app) as client:
        made = create(client)
    assert made["title"] == "Untitled" and made["cells"] == [] and made["tags"] == []


def test_a_stale_edit_is_409_and_says_which_revision_is_current():
    app, _ = make_app()
    with TestClient(app) as client:
        nid = create(client, title="v1")["id"]
        client.patch(f"/api/notebooks/{nid}", json={"title": "v2"})
        stale = client.patch(f"/api/notebooks/{nid}", json={"title": "mine", "revision": 1})
        assert stale.status_code == 409 and stale.headers["x-current-revision"] == "2"
        assert client.get(f"/api/notebooks/{nid}").json()["title"] == "v2"


def test_duplicate_copies_the_content():
    app, _ = make_app()
    with TestClient(app) as client:
        original = create(client, title="Orig", cells=[{"source": "1"}])
        copy = client.post(f"/api/notebooks/{original['id']}/duplicate")
        assert copy.status_code == 201 and copy.json()["title"] == "Orig (copy)"
        named = client.post(f"/api/notebooks/{original['id']}/duplicate", json={"title": "Mine"})
        assert named.json()["title"] == "Mine"


# -- cells --------------------------------------------------------------------------------
def test_cells_can_be_added_edited_moved_and_deleted():
    app, _ = make_app()
    with TestClient(app) as client:
        nid = create(client)["id"]
        base = f"/api/notebooks/{nid}/cells"
        first = client.post(base, json={"kind": "nix", "source": "a"})
        assert first.status_code == 201 and first.json()["revision"] == 2
        cid = first.json()["cell"]["id"]
        client.post(base, json={"kind": "markdown", "source": "# top", "index": 0})
        edit = client.patch(f"{base}/{cid}", json={"source": "b", "revision": 3})
        assert edit.status_code == 200 and edit.json()["cell"]["source"] == "b"
        moved = client.post(f"{base}/{cid}/move", json={"index": 0})
        assert moved.status_code == 200
        order = [c["source"] for c in client.get(f"/api/notebooks/{nid}").json()["cells"]]
        assert order == ["b", "# top"]
        gone = client.delete(f"{base}/{cid}", params={"revision": moved.json()["revision"]})
        assert gone.status_code == 200 and gone.json()["cell"] is None
        assert client.delete(f"{base}/{cid}").status_code == 404


def test_running_a_stored_cell_saves_its_output():
    app, _ = make_app()
    with TestClient(app) as client:
        made = create(client, cells=[{"kind": "nix", "source": "let x = 2; in x * 21"}])
        nid, cid = made["id"], made["cells"][0]["id"]
        ran = client.post(f"/api/notebooks/{nid}/cells/{cid}/run")
        assert ran.status_code == 200
        body = ran.json()
        assert body["stored"] is True and body["execution"]["stdout"] == "42\n"
        assert body["cell"]["execution_count"] == 1 and body["cell"]["last_run"]["ok"] is True
        saved = client.get(f"/api/notebooks/{nid}").json()
        assert saved["revision"] == 1 and saved["cells"][0]["outputs"][0]["text"] == "42\n"
        with_timeout = client.post(f"/api/notebooks/{nid}/cells/{cid}/run", json={"timeout": 2})
        assert with_timeout.json()["cell"]["execution_count"] == 2
        assert client.delete(f"/api/notebooks/{nid}/cells/{cid}/outputs").json() == {"cleared": 1}
        assert client.delete(f"/api/notebooks/{nid}/outputs").json() == {"cleared": 0}


def test_a_markdown_cell_cannot_be_run():
    app, _ = make_app()
    with TestClient(app) as client:
        made = create(client, cells=[{"kind": "markdown", "source": "# hi"}])
        response = client.post(f"/api/notebooks/{made['id']}/cells/{made['cells'][0]['id']}/run")
    assert response.status_code == 422 and "markdown" in response.json()["detail"]


# -- export and import --------------------------------------------------------------------
@pytest.mark.parametrize(
    "name,media",
    [
        ("ipynb", "application/x-ipynb+json"),
        ("json", "application/json"),
        ("nix", "text/x-nix"),
    ],
)
def test_every_format_downloads_with_its_type_and_a_file_name(name, media):
    app, _ = make_app()
    with TestClient(app) as client:
        nid = create(client, title="My notes", cells=[{"source": "1 + 1"}])["id"]
        response = client.get(f"/api/notebooks/{nid}/export", params={"format": name})
    assert response.status_code == 200 and response.headers["content-type"].startswith(media)
    assert f"My-notes.{name}" in response.headers["content-disposition"]


def test_a_notebook_survives_export_and_import_over_http():
    app, _ = make_app()
    with TestClient(app) as client:
        original = create(
            client,
            title="Trip",
            tags=["a"],
            cells=[{"kind": "markdown", "source": "# Hi"}, {"kind": "nix", "source": "1 + 1"}],
        )
        for name in ("ipynb", "json", "nix"):
            exported = client.get(
                f"/api/notebooks/{original['id']}/export", params={"format": name}
            )
            via_json = client.post("/api/notebooks/import", json={"content": exported.text})
            via_raw = client.post(
                "/api/notebooks/import/raw",
                content=exported.content,
                params={"filename": f"trip.{name}"},
            )
            for response in (via_json, via_raw):
                assert response.status_code == 201, response.text
                copy = response.json()["notebook"]
                assert copy["title"] == "Trip" and copy["tags"] == ["a"]
                assert [c["source"] for c in copy["cells"]] == ["# Hi", "1 + 1"]


def test_importing_garbage_and_oversized_files_is_refused():
    app, _ = make_app({"ARCHE_NOTEBOOKS_MAX_IMPORT_BYTES": "50"})
    with TestClient(app) as client:
        garbage = client.post("/api/notebooks/import", json={"content": "{", "format": "ipynb"})
        assert garbage.status_code == 422 and "JSON" in garbage.json()["detail"]
        unknown = client.post("/api/notebooks/import", json={"content": "x", "format": "pdf"})
        assert unknown.status_code == 422
        big = client.post("/api/notebooks/import/raw", content=b"x" * 51)
        assert big.status_code == 413
        not_text = client.post("/api/notebooks/import/raw", content=b"\xff\xfe\x00")
        assert not_text.status_code == 422


# -- search -------------------------------------------------------------------------------
def test_tags_and_search():
    app, _ = make_app()
    with TestClient(app) as client:
        create(
            client,
            title="Flake notes",
            tags=["nix"],
            cells=[{"kind": "bash", "source": "nix flake check"}],
        )
        assert client.get("/api/tags").json() == [{"tag": "nix", "count": 1}]
        hits = client.get("/api/search", params={"q": "flake"}).json()
        assert [h["match"] for h in hits] == ["title", "cell"] and hits[1]["kind"] == "bash"
        only_bash = client.get("/api/search", params={"q": "flake", "kind": "bash"}).json()
        assert [h["match"] for h in only_bash] == ["cell"]
        assert client.get("/api/search", params={"tag": "nix"}).json()[0]["match"] == "tag"
        assert client.get("/api/search").status_code == 422
        assert [f["name"] for f in client.get("/api/formats").json()] == ["ipynb", "json", "nix"]


# -- validation and limits ----------------------------------------------------------------
@pytest.mark.parametrize(
    "body",
    [
        {"title": ""},
        {"cells": [{"kind": "python"}]},
        {"cells": [{"mode": "build"}]},
        {"tags": "not a list"},
        {"cells": [{"source": "a\u0000b"}]},
    ],
)
def test_bad_notebooks_are_422(body):
    app, _ = make_app()
    with TestClient(app) as client:
        assert client.post("/api/notebooks", json=body).status_code == 422


def test_bad_arguments_are_422():
    app, _ = make_app()
    with TestClient(app) as client:
        nid = create(client, cells=[{"source": "1"}])["id"]
        assert client.get("/api/notebooks", params={"limit": 0}).status_code == 422
        assert client.get("/api/notebooks", params={"offset": -1}).status_code == 422
        assert client.get("/api/notebooks", params={"order": "random"}).status_code == 422
        assert client.post(f"/api/notebooks/{nid}/cells", json={"index": -1}).status_code == 422
        assert client.post(f"/api/notebooks/{nid}/cells", json={"index": 5}).status_code == 422
        assert client.patch(f"/api/notebooks/{nid}", json={"revision": 0}).status_code == 422


def test_configured_limits_answer_413():
    app, _ = make_app({"ARCHE_NOTEBOOKS_MAX_CELLS": "1"})
    with TestClient(app) as client:
        response = client.post("/api/notebooks", json={"cells": [{"source": "1"}, {"source": "2"}]})
    assert response.status_code == 413 and "2 cells" in response.json()["detail"]


@pytest.mark.parametrize(
    "method,path",
    [
        ("get", "/api/notebooks/nope"),
        ("patch", "/api/notebooks/nope"),
        ("delete", "/api/notebooks/nope"),
        ("post", "/api/notebooks/nope/duplicate"),
        ("get", "/api/notebooks/nope/export"),
        ("post", "/api/notebooks/nope/cells"),
        ("post", "/api/notebooks/nope/cells/x/run"),
        ("delete", "/api/notebooks/nope/outputs"),
    ],
)
def test_an_unknown_notebook_is_404_on_every_route(method, path):
    app, _ = make_app()
    with TestClient(app) as client:
        # a body is sent because some routes require one: without it FastAPI answers 422
        # before the handler can say the notebook does not exist
        assert client.request(method.upper(), path, json={}).status_code == 404


# -- persistence --------------------------------------------------------------------------
def test_notebooks_survive_restarting_the_app(tmp_path):
    env = {"ARCHE_DB_PATH": str(tmp_path / "studio.sqlite3"), "ARCHE_AUTH_MODE": "open"}
    app, _ = make_app(env)
    with TestClient(app) as client:
        nid = create(client, title="Kept", cells=[{"source": "1 + 1"}])["id"]
        client.post(
            f"/api/notebooks/{nid}/cells/{client.get(f'/api/notebooks/{nid}').json()['cells'][0]['id']}/run"
        )
    again, _ = make_app(env)
    with TestClient(again) as client:
        kept = client.get(f"/api/notebooks/{nid}").json()
    assert kept["title"] == "Kept" and kept["cells"][0]["outputs"][0]["text"] == "2\n"


# -- streaming ----------------------------------------------------------------------------
def events_of(response):
    """``[(event name, data)]`` from a server-sent-events response body."""
    found, name = [], None
    for line in response.text.splitlines():
        if line.startswith("event: "):
            name = line[len("event: ") :]
        elif line.startswith("data: "):
            found.append((name, json.loads(line[len("data: ") :])))
    return found


def test_a_stored_cell_streams_server_sent_events_and_saves_the_result():
    app, _ = make_app()
    with TestClient(app) as client:
        made = create(client, cells=[{"kind": "nix", "source": "let x = 2; in x * 21"}])
        nid, cid = made["id"], made["cells"][0]["id"]
        response = client.post(f"/api/notebooks/{nid}/cells/{cid}/run/stream")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.headers["cache-control"] == "no-cache"
        events = events_of(response)
        assert [name for name, _ in events] == ["started", "output", "finished"]
        assert events[1][1] == {"cell_id": cid, "stream": "stdout", "text": "42\n"}
        assert events[2][1]["stored"] is True and events[2][1]["cell"]["execution_count"] == 1
        saved = client.get(f"/api/notebooks/{nid}").json()
        assert saved["cells"][0]["outputs"][0]["text"] == "42\n" and saved["revision"] == 1


def test_a_whole_notebook_streams_every_cell_and_stops_at_a_failure():
    app, _ = make_app()
    with TestClient(app) as client:
        made = create(client, cells=[{"source": "1 + 1"}, {"source": "not nix"}, {"source": "2"}])
        response = client.post(f"/api/notebooks/{made['id']}/run/stream")
        names = [name for name, _ in events_of(response)]
        assert names == [
            "started",
            "output",
            "finished",
            "started",
            "output",
            "finished",
            "skipped",
            "done",
        ]
        assert events_of(response)[-1][1] == {"ran": 2, "failed": 1, "skipped": 1, "stopped": True}
        carry_on = client.post(
            f"/api/notebooks/{made['id']}/run/stream", json={"stop_on_error": False}
        )
        assert events_of(carry_on)[-1][1]["skipped"] == 0
        chosen = client.post(
            f"/api/notebooks/{made['id']}/run/stream", json={"cells": [made["cells"][0]["id"]]}
        )
        assert events_of(chosen)[-1][1]["ran"] == 1


def test_streaming_refusals_are_ordinary_http_errors_sent_before_the_stream():
    app, _ = make_app()
    with TestClient(app) as client:
        made = create(client, cells=[{"kind": "markdown", "source": "# hi"}, {"source": "1 + 1"}])
        text, code = (c["id"] for c in made["cells"])
        base = f"/api/notebooks/{made['id']}"
        assert client.post(f"{base}/cells/{text}/run/stream").status_code == 422
        assert client.post(f"{base}/cells/ghost/run/stream").status_code == 404
        assert client.post("/api/notebooks/nope/run/stream").status_code == 404
        assert client.post(f"{base}/run/stream", json={"cells": [text]}).status_code == 422
        assert client.post(f"{base}/run/stream", json={"timeout": 0}).status_code == 422
        refused = client.post("/api/run/stream", json={"code": "  "})
        assert (
            refused.status_code == 422
            and "text/event-stream" not in refused.headers["content-type"]
        )
        assert client.post(f"{base}/cells/{code}/run/stream").status_code == 200


def test_the_one_off_run_streams_too():
    app, _ = make_app()
    with TestClient(app) as client:
        response = client.post("/api/run/stream", json={"code": "1 + 1"})
        assert [name for name, _ in events_of(response)] == ["started", "output", "finished"]
        assert events_of(response)[-1][1]["execution"]["stdout"] == "2\n"
