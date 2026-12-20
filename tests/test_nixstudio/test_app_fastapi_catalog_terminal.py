"""The catalog and terminal APIs through real FastAPI. Skipped unless fastapi and httpx are
installed (``uv sync`` installs them: fastapi comes with the ``api`` extra, httpx with the dev
group). Nothing here needs Nix: the simulated runner answers, and the machine is in memory."""

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

from arche.settings import EnvSource, SettingsApi
from nixstudio.app import build_engine, create_app

SESSIONS = "/api/terminal/sessions"


def make_app(env=None):
    environ = {
        "ARCHE_LOG_CONSOLE": "false",
        "ARCHE_RUNNER_MODE": "simulated",
        "ARCHE_DB_PATH": ":memory:",
        "ARCHE_AUTH_MODE": "open",  # these tests are about the API, not sign-in
        "ARCHE_NIX_COMMAND": "no-such-nix-anywhere",  # the same result on every machine
        **(env or {}),
    }
    return create_app(build_engine(SettingsApi(sources=[EnvSource(environ=environ)])))


def open_terminal(client, **body):
    response = client.post(SESSIONS, json=body)
    assert response.status_code == 201, response.text
    return response.json()


def type_line(client, session_id, line):
    response = client.post(f"{SESSIONS}/{session_id}/exec", json={"line": line})
    assert response.status_code == 200, response.text
    return response.json()


# -- the document and /health ---------------------------------------------------------------
def test_the_openapi_document_lists_every_catalog_and_terminal_route():
    with TestClient(make_app()) as client:
        paths = client.get("/openapi.json").json()["paths"]
    assert {
        "/api/catalog",
        "/api/catalog/tags",
        "/api/catalog/status",
        "/api/catalog/{entry_id}",
        "/api/catalog/{entry_id}/inject",
        "/api/terminal/sessions",
        "/api/terminal/sessions/{session_id}",
        "/api/terminal/sessions/{session_id}/exec",
        "/api/terminal/sessions/{session_id}/history",
        "/api/terminal/commands",
        "/api/terminal/status",
    } <= set(paths)


def test_health_includes_the_catalog_and_the_terminal():
    with TestClient(make_app()) as client:
        components = client.get("/health").json()["components"]
    catalog = components["nixstudio.catalog"]["data"]
    assert catalog == {"entries": 13, "tags": 15, "can_inject": True}
    assert components["nixstudio.terminal"]["status"] == "ok"
    assert components["nixstudio.terminal"]["data"]["eval"] is True


# -- the catalog ----------------------------------------------------------------------------
def test_the_catalog_is_browsed_filtered_and_paged():
    with TestClient(make_app()) as client:
        page = client.get("/api/catalog", params={"limit": 5}).json()
        assert (page["total"], page["limit"], page["offset"], len(page["items"])) == (13, 5, 0, 5)
        assert page["items"][0].keys() >= {"id", "title", "summary", "level", "needs", "tags"}
        rest = client.get("/api/catalog", params={"limit": 5, "offset": 5}).json()
        assert not {i["id"] for i in page["items"]} & {i["id"] for i in rest["items"]}
        advanced = client.get("/api/catalog", params={"level": "advanced"}).json()
        assert advanced["total"] >= 1 and {i["level"] for i in advanced["items"]} == {"advanced"}
        hashes = client.get("/api/catalog", params={"q": "hash", "tag": "hashes"}).json()
        assert hashes["total"] >= 1
        assert client.get("/api/catalog", params={"tag": "nope"}).json()["total"] == 0


def test_bad_catalog_arguments_are_422():
    with TestClient(make_app()) as client:
        for params in ({"limit": 0}, {"offset": -1}, {"level": "expert"}, {"needs": "internet"}):
            assert client.get("/api/catalog", params=params).status_code == 422, params


def test_tags_status_and_one_entry():
    with TestClient(make_app()) as client:
        tags = client.get("/api/catalog/tags").json()
        assert tags[0] == {"tag": "derivation", "count": 9} and len(tags) == 15
        status = client.get("/api/catalog/status").json()
        assert (status["entries"], status["can_inject"]) == (13, True)
        assert status["simulated_answers"] == 10
        entry = client.get("/api/catalog/why-builds-differ").json()
        assert entry["diff"] == ["sample:hello", "sample:hello-patched"] and entry["cells"]
        assert entry["cells"][0]["kind"] == "markdown"
        missing = client.get("/api/catalog/nope")
        assert missing.status_code == 404
        assert "no catalog entry 'nope'" in missing.json()["detail"]


def test_injecting_makes_a_notebook_whose_cells_run_with_the_expected_output():
    with TestClient(make_app()) as client:
        done = client.post("/api/catalog/names-and-versions/inject")
        assert done.status_code == 201, done.text
        body = done.json()
        assert (body["created"], body["revision"]) == (True, 1)
        assert body["entry"] == "names-and-versions"
        notebook = client.get(f"/api/notebooks/{body['notebook_id']}").json()
        assert [c["source"] for c in notebook["cells"]] == [c["source"] for c in body["cells"]]
        assert "catalog" in notebook["tags"]
        entry = client.get("/api/catalog/names-and-versions").json()
        expected = {c["source"]: c["expected"] for c in entry["cells"] if c["expected"] is not None}
        ran = 0
        for cell in notebook["cells"]:
            if cell["source"] in expected:
                url = f"/api/notebooks/{notebook['id']}/cells/{cell['id']}/run"
                assert client.post(url).json()["execution"]["stdout"] == expected[cell["source"]]
                ran += 1
        assert ran >= 1


def test_injecting_into_an_existing_notebook_and_the_ways_it_can_be_refused():
    with TestClient(make_app({"ARCHE_NOTEBOOKS_MAX_CELLS": "5"})) as client:
        made = client.post("/api/notebooks", json={"cells": [{"source": "keep"}]}).json()
        url = "/api/catalog/hashing/inject"
        added = client.post(url, json={"notebook_id": made["id"], "index": 0, "revision": 1})
        assert added.status_code == 201 and added.json()["created"] is False
        assert added.json()["revision"] == 2
        stale = client.post(url, json={"notebook_id": made["id"], "revision": 1})
        assert stale.status_code == 409 and stale.headers["x-current-revision"] == "2"
        assert client.post(url, json={"notebook_id": "missing"}).status_code == 404
        big = "/api/catalog/names-and-versions/inject"
        assert client.post(big, json={"notebook_id": made["id"]}).status_code == 413
        both = client.post(url, json={"notebook_id": made["id"], "title": "x"})
        assert both.status_code == 422
        assert "only applies to a new notebook" in both.json()["detail"]
        assert client.post("/api/catalog/nope/inject").status_code == 404
        cells = client.get(f"/api/notebooks/{made['id']}").json()["cells"]
        assert len(cells) == 1 + 3  # the refused attempts added nothing


def test_bad_injection_bodies_are_422():
    with TestClient(make_app()) as client:
        for body in ({"index": -1}, {"revision": 0}, {"notebook_id": 5}):
            response = client.post("/api/catalog/hashing/inject", json=body)
            assert response.status_code == 422, body


def test_a_new_notebook_can_be_named_when_injected():
    with TestClient(make_app()) as client:
        done = client.post("/api/catalog/hashing/inject", json={"title": "My hashes"}).json()
        assert client.get(f"/api/notebooks/{done['notebook_id']}").json()["title"] == "My hashes"


# -- the terminal ---------------------------------------------------------------------------
def test_a_terminal_is_opened_read_listed_and_closed():
    with TestClient(make_app()) as client:
        opened = open_terminal(client)
        assert opened["prompt"] == "[demo@nixos:~]$ " and opened["mode"] == "shell"
        assert client.post(SESSIONS).status_code == 201  # no body at all is fine
        named = open_terminal(client, hostname="lab-1")
        assert named["hostname"] == "lab-1"
        listing = client.get(SESSIONS).json()
        assert [s["id"] for s in listing][0] == opened["id"] and len(listing) == 3
        assert client.get(f"{SESSIONS}/{opened['id']}").json()["id"] == opened["id"]
        closed = client.delete(f"{SESSIONS}/{opened['id']}")
        assert closed.status_code == 204 and closed.content == b""
        assert client.get(f"{SESSIONS}/{opened['id']}").status_code == 404


def test_a_line_is_typed_and_answered_like_a_terminal():
    with TestClient(make_app()) as client:
        session = open_terminal(client)["id"]
        ok = type_line(client, session, "mkdir work && cd work && echo here")
        assert (ok["stdout"], ok["exit_code"], ok["ok"], ok["ended"]) == ("here\n", 0, True, False)
        assert (ok["cwd"], ok["prompt"]) == ("/home/demo/work", "[demo@nixos:~/work]$ ")
        failed = type_line(client, session, "nonesuch")
        # a mistake in a typed line is output and a status, not an HTTP error
        assert (failed["exit_code"], failed["ok"]) == (127, False)
        assert failed["stderr"] == "bash: nonesuch: command not found\n"
        assert type_line(client, session, "nix eval --expr '1 + 1'")["stdout"] == "2\n"


def test_a_whole_nixos_session_over_http():
    config = "/etc/nixos/configuration.nix"
    with TestClient(make_app()) as client:
        session = open_terminal(client)["id"]
        assert type_line(client, session, "hello")["exit_code"] == 127
        type_line(client, session, "nix-env -iA nixos.hello")
        assert type_line(client, session, "hello")["stdout"] == "Hello, world!\n"
        type_line(client, session, f"echo 'services.openssh.enable = true;' >> {config}")
        switched = type_line(client, session, "sudo nixos-rebuild switch")
        assert switched["exit_code"] == 0 and "sshd.service" in switched["stderr"]
        assert type_line(client, session, "systemctl is-active sshd")["stdout"] == "active\n"
        history = client.get(f"{SESSIONS}/{session}/history").json()
        assert history[0] == {"number": 1, "line": "hello", "exit_code": 127}
        last = client.get(f"{SESSIONS}/{session}/history", params={"limit": 1}).json()
        assert last[0]["line"] == "systemctl is-active sshd"


def test_exit_ends_the_session():
    with TestClient(make_app()) as client:
        session = open_terminal(client)["id"]
        assert type_line(client, session, "exit")["ended"] is True
        assert client.get(f"{SESSIONS}/{session}").status_code == 404


def test_lines_that_cannot_be_accepted_are_422_and_unknown_sessions_404():
    with TestClient(make_app()) as client:
        session = open_terminal(client)["id"]
        url = f"{SESSIONS}/{session}/exec"
        assert client.post(url, json={}).status_code == 422  # no line
        assert client.post(url, json={"line": 5}).status_code == 422  # not text
        too_long = client.post(url, json={"line": "x" * 5000})
        assert too_long.status_code == 422 and "the limit is 4096" in too_long.json()["detail"]
        assert client.post(url, json={"line": "a\u0000b"}).status_code == 422
        history = client.get(f"{SESSIONS}/{session}/history", params={"limit": 0})
        assert history.status_code == 422
        assert client.post(SESSIONS, json={"hostname": "bad name"}).status_code == 422
        assert client.post(SESSIONS, json={"hostname": 5}).status_code == 422


@pytest.mark.parametrize(
    "method,path",
    [
        ("get", f"{SESSIONS}/nope"),
        ("delete", f"{SESSIONS}/nope"),
        ("post", f"{SESSIONS}/nope/exec"),
        ("get", f"{SESSIONS}/nope/history"),
    ],
)
def test_an_unknown_session_is_404_on_every_route(method, path):
    with TestClient(make_app()) as client:
        # a body is sent because the exec route requires one: without it FastAPI answers 422
        # before the handler can say the session does not exist
        assert client.request(method.upper(), path, json={"line": "ls"}).status_code == 404


def test_only_so_many_terminals_may_be_open():
    with TestClient(make_app({"ARCHE_TERMINAL_MAX_SESSIONS": "2"})) as client:
        first = open_terminal(client)
        open_terminal(client)
        refused = client.post(SESSIONS)
        assert refused.status_code == 429 and "2 terminal sessions" in refused.json()["detail"]
        client.delete(f"{SESSIONS}/{first['id']}")
        assert client.post(SESSIONS).status_code == 201


def test_the_commands_and_the_status():
    with TestClient(make_app()) as client:
        commands = client.get("/api/terminal/commands").json()
        names = {c["name"] for c in commands}
        assert len(commands) == 36 and {"ls", "nix", "nixos-rebuild"} <= names
        assert client.get("/api/terminal/status").json() == {
            "sessions": 0,
            "max_sessions": 8,
            "commands": 36,
            "packages": 30,
            "eval_available": True,
        }


def test_evaluation_can_be_switched_off_and_everything_else_still_works():
    with TestClient(make_app({"ARCHE_TERMINAL_EVAL_ENABLED": "false"})) as client:
        session = open_terminal(client)["id"]
        refused = type_line(client, session, "nix eval --expr 1")
        assert refused["exit_code"] == 1
        assert "not available in this terminal" in refused["stderr"]
        assert type_line(client, session, "echo fine")["stdout"] == "fine\n"
        assert client.get("/api/terminal/status").json()["eval_available"] is False


def test_every_response_carries_a_request_id():
    with TestClient(make_app()) as client:
        assert len(client.get("/api/terminal/status").headers["x-request-id"]) >= 16
        assert len(client.get("/api/catalog/status").headers["x-request-id"]) >= 16
