"""API tokens through real FastAPI. Skipped unless fastapi and httpx are installed (``uv sync``
installs them). The identity provider is a fake: nothing here needs a network."""

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from auth_fakes import FakeProvider, providers_of
from fastapi.testclient import TestClient

from arche.settings import EnvSource, SettingsApi
from nixstudio.app import build_engine, create_app
from nixstudio.auth import AuthApi


def make_app(env=None):
    environ = {
        "ARCHE_LOG_CONSOLE": "false",
        "ARCHE_RUNNER_MODE": "simulated",
        "ARCHE_DB_PATH": ":memory:",
        **(env or {}),
    }
    provider = FakeProvider()
    auth = AuthApi(providers=providers_of(provider))
    engine = build_engine(SettingsApi(sources=[EnvSource(environ=environ)]), auth=auth)
    return create_app(engine), provider


def sign_in(client, provider):
    """A member signing in at a browser (the cookie stays in the client)."""
    client.get("/api/auth/login/fake", follow_redirects=False)
    done = client.get(
        "/api/auth/callback/fake",
        params={"code": "c", "state": provider.state},
        follow_redirects=False,
    )
    assert done.status_code == 303


def make_token(browser, scopes=("read",), **more):
    made = browser.post("/api/auth/tokens", json={"name": "ci", "scopes": list(scopes), **more})
    assert made.status_code == 201, made.text
    return made.json()


def auth_header(token):
    return {"Authorization": f"Bearer {token['token']}"}


# -- a script acts as its owner -----------------------------------------------------------
def test_a_script_with_a_token_reads_and_writes_as_its_owner():
    app, provider = make_app()
    with TestClient(app) as browser, TestClient(app) as script:
        sign_in(browser, provider)
        browser.post("/api/notebooks", json={"title": "from the browser"})
        token = make_token(browser, ["read", "write"])
        listed = script.get("/api/notebooks", headers=auth_header(token))
        assert listed.status_code == 200
        assert [n["title"] for n in listed.json()["items"]] == ["from the browser"]
        made = script.post(
            "/api/notebooks", json={"title": "from a script"}, headers=auth_header(token)
        )
        assert made.status_code == 201
        titles = {n["title"] for n in browser.get("/api/notebooks").json()["items"]}
        assert titles == {"from the browser", "from a script"}


def test_who_am_i_shows_the_token_and_no_session():
    app, provider = make_app()
    with TestClient(app) as browser, TestClient(app) as script:
        sign_in(browser, provider)
        token = make_token(browser, ["read"])
        me = script.get("/api/auth/me", headers=auth_header(token)).json()
    assert me["session"] is None and me["token"]["id"] == token["id"]
    assert me["token"]["scopes"] == ["read"] and "token" not in me["token"]
    assert me["user"]["name"] == "Ada Lovelace"


# -- scopes -------------------------------------------------------------------------------
def test_a_read_only_token_cannot_change_anything():
    app, provider = make_app()
    with TestClient(app) as browser, TestClient(app) as script:
        sign_in(browser, provider)
        token = make_token(browser, ["read"])
        refused = script.post("/api/notebooks", json={"title": "x"}, headers=auth_header(token))
    assert refused.status_code == 403
    assert refused.headers["www-authenticate"] == 'Bearer error="insufficient_scope", scope="write"'
    assert "write" in refused.json()["detail"]


def test_running_code_is_its_own_scope_and_independent_of_read_and_write():
    app, provider = make_app()
    with TestClient(app) as browser, TestClient(app) as script:
        sign_in(browser, provider)
        no_run = make_token(browser, ["read", "write"])
        only_run = make_token(browser, ["run"])
        code = {"code": "1 + 1"}
        denied = script.post("/api/run", json=code, headers=auth_header(no_run))
        assert denied.status_code == 403 and 'scope="run"' in denied.headers["www-authenticate"]
        allowed = script.post("/api/run", json=code, headers=auth_header(only_run))
        assert allowed.status_code == 200 and allowed.json()["ok"] is True
        assert script.get("/api/notebooks", headers=auth_header(only_run)).status_code == 403
        stream = script.post("/api/run/stream", json=code, headers=auth_header(no_run))
        assert stream.status_code == 403


def test_the_documentation_names_the_routes_that_need_the_run_scope():
    app, _ = make_app()
    with TestClient(app) as client:
        paths = client.get("/openapi.json").json()["paths"]
    for path in ("/api/run", "/api/run/stream"):
        assert paths[path]["post"]["x-scope"] == "run"
    assert paths["/api/terminal/sessions/{session_id}/exec"]["post"]["x-scope"] == "run"
    assert "x-scope" not in paths["/api/notebooks"]["get"]


# -- what a token can never do ------------------------------------------------------------
def test_a_token_cannot_make_tokens_or_manage_sessions_or_the_account():
    app, provider = make_app()
    with TestClient(app) as browser, TestClient(app) as script:
        sign_in(browser, provider)
        token = make_token(browser, ["read", "write", "run"])
        header = auth_header(token)
        body = {"name": "more", "scopes": ["read"]}
        assert script.post("/api/auth/tokens", json=body, headers=header).status_code == 403
        assert script.get("/api/auth/tokens", headers=header).status_code == 403
        assert script.get("/api/auth/sessions", headers=header).status_code == 403
        assert script.delete("/api/auth/me", headers=header).status_code == 403
        assert browser.get("/api/notebooks").status_code == 200  # nothing was deleted
        assert len(browser.get("/api/auth/tokens").json()) == 1


def test_demo_accounts_have_no_tokens():
    app, _ = make_app()
    with TestClient(app) as client:
        assert client.post("/api/auth/demo").status_code == 201
        refused = client.post("/api/auth/tokens", json={"name": "x", "scopes": ["read"]})
    assert refused.status_code == 403


# -- bad credentials ----------------------------------------------------------------------
@pytest.mark.parametrize("value", ["Bearer nxs_nope", "Bearer ", "Bearer garbage", "bearer"])
def test_a_wrong_token_is_401_and_a_valid_cookie_does_not_rescue_it(value):
    app, provider = make_app()
    with TestClient(app) as browser:
        sign_in(browser, provider)
        assert browser.get("/api/notebooks").status_code == 200
        refused = browser.get("/api/notebooks", headers={"Authorization": value})
    assert refused.status_code == 401
    assert refused.headers["www-authenticate"] == "Bearer"


def test_no_credential_at_all_is_401_and_says_how_to_authenticate():
    app, _ = make_app()
    with TestClient(app) as client:
        refused = client.get("/api/notebooks")
    assert refused.status_code == 401 and refused.headers["www-authenticate"] == "Bearer"


def test_another_authorization_scheme_does_not_get_in_the_way_of_the_cookie():
    app, provider = make_app()
    with TestClient(app) as browser:
        sign_in(browser, provider)
        ok = browser.get("/api/notebooks", headers={"Authorization": "Basic dXNlcjpwYXNz"})
    assert ok.status_code == 200


# -- the life of a token ------------------------------------------------------------------
def test_the_secret_is_shown_once_listed_tokens_never_show_it_and_revoking_is_immediate():
    app, provider = make_app()
    with TestClient(app) as browser, TestClient(app) as script:
        sign_in(browser, provider)
        made = browser.post(
            "/api/auth/tokens", json={"name": " laptop ", "scopes": ["write", "read"]}
        )
        token = made.json()
        assert made.headers["cache-control"] == "no-store"
        assert token["token"].startswith("nxs_") and token["name"] == "laptop"
        assert token["scopes"] == ["read", "write"] and token["hint"] == token["token"][-4:]

        listing = browser.get("/api/auth/tokens").json()
        assert [t["id"] for t in listing] == [token["id"]]
        assert "token" not in listing[0] and token["token"] not in str(listing)
        assert listing[0]["last_used_at"] is None

        assert script.get("/api/notebooks", headers=auth_header(token)).status_code == 200
        assert browser.get("/api/auth/tokens").json()[0]["last_used_at"] is not None

        assert browser.delete(f"/api/auth/tokens/{token['id']}").status_code == 204
        assert script.get("/api/notebooks", headers=auth_header(token)).status_code == 401
        assert browser.delete(f"/api/auth/tokens/{token['id']}").status_code == 404


def test_a_token_survives_signing_out_but_not_deleting_the_account():
    app, provider = make_app()
    with TestClient(app) as browser, TestClient(app) as script:
        sign_in(browser, provider)
        token = make_token(browser, ["read"])
        browser.post("/api/auth/logout")
        assert script.get("/api/notebooks", headers=auth_header(token)).status_code == 200
        sign_in(browser, provider)
        assert browser.delete("/api/auth/me").status_code == 200
        assert script.get("/api/notebooks", headers=auth_header(token)).status_code == 401


def test_each_account_sees_and_revokes_only_its_own_tokens():
    app, provider = make_app()
    with TestClient(app) as ada, TestClient(app) as grace:
        sign_in(ada, provider)
        mine = make_token(ada, ["read"])
        provider.identity_value = type(provider.identity_value)(
            "subject-2", "Grace", "g@example.org"
        )
        sign_in(grace, provider)
        assert grace.get("/api/auth/tokens").json() == []
        assert grace.delete(f"/api/auth/tokens/{mine['id']}").status_code == 404
        assert len(ada.get("/api/auth/tokens").json()) == 1


# -- what may be asked for ----------------------------------------------------------------
@pytest.mark.parametrize(
    "body",
    [
        {"name": "x", "scopes": []},
        {"name": "x", "scopes": ["admin"]},
        {"name": "", "scopes": ["read"]},
        {"name": "x", "scopes": ["read"], "ttl_days": 0},
        {"name": "x", "scopes": ["read"], "ttl_days": 366},  # longer than the server allows
    ],
)
def test_a_token_that_cannot_be_made_is_422(body):
    app, provider = make_app()
    with TestClient(app) as browser:
        sign_in(browser, provider)
        assert browser.post("/api/auth/tokens", json=body).status_code == 422


def test_an_account_may_have_only_so_many_tokens():
    app, provider = make_app({"ARCHE_AUTH_MAX_TOKENS": "2"})
    with TestClient(app) as browser:
        sign_in(browser, provider)
        first = make_token(browser)
        make_token(browser)
        full = browser.post("/api/auth/tokens", json={"name": "3", "scopes": ["read"]})
        assert full.status_code == 409
        assert browser.delete(f"/api/auth/tokens/{first['id']}").status_code == 204
        make_token(browser)


# -- the routes that stream a run ask for the run scope too ---------------------------------
def test_a_token_without_run_cannot_run_cells_through_the_streaming_routes_either():
    app, provider = make_app()
    with TestClient(app) as browser, TestClient(app) as script:
        sign_in(browser, provider)
        notebook = browser.post("/api/notebooks", json={"cells": [{"source": "1 + 1"}]}).json()
        nid, cid = notebook["id"], notebook["cells"][0]["id"]
        no_run = auth_header(make_token(browser, ["read", "write"]))
        with_run = auth_header(make_token(browser, ["run"]))
        for path in (
            f"/api/notebooks/{nid}/cells/{cid}/run",
            f"/api/notebooks/{nid}/cells/{cid}/run/stream",
            f"/api/notebooks/{nid}/run/stream",
        ):
            denied = script.post(path, headers=no_run)
            assert denied.status_code == 403, path
            assert 'scope="run"' in denied.headers["www-authenticate"]
        # a run-only token passes the scope check; what the cell run then needs from the notebook
        # is the owner's, so it is not refused for its scope
        allowed = script.post(f"/api/notebooks/{nid}/cells/{cid}/run/stream", headers=with_run)
        assert allowed.status_code == 200


# -- demo accounts ------------------------------------------------------------------------------
def test_starting_demo_accounts_is_rationed_and_says_so_with_a_retry_time():
    app, _ = make_app()
    with TestClient(app) as client:
        for _ in range(3):
            assert client.post("/api/auth/demo").status_code == 201
        refused = client.post("/api/auth/demo")
    assert refused.status_code == 429 and int(refused.headers["retry-after"]) >= 1


def test_a_private_demo_asks_for_its_password():
    app, _ = make_app({"ARCHE_AUTH_DEMO_PASSWORD": "letmein"})
    with TestClient(app) as client:
        assert client.get("/api/auth/providers").json()["demo"]["needs_password"] is True
        assert client.post("/api/auth/demo").status_code == 403
        assert client.post("/api/auth/demo", json={"password": "guess"}).status_code == 403
        made = client.post("/api/auth/demo", json={"password": "letmein"})
    assert made.status_code == 201 and made.json()["user"]["kind"] == "demo"


def test_a_demo_account_cannot_run_bash_but_can_run_nix():
    app, _ = make_app({"ARCHE_RUNNER_BASH_ENABLED": "true"})
    with TestClient(app) as client:
        assert client.post("/api/auth/demo").status_code == 201
        refused = client.post("/api/run", json={"code": "echo hi", "kind": "bash"})
        assert refused.status_code == 403 and "signed-in" in refused.json()["detail"]
        assert client.post("/api/run", json={"code": "1 + 1"}).status_code == 200


def test_demo_rationing_works_the_same_with_allowances_kept_in_the_database():
    app, _ = make_app({"ARCHE_LIMITS_STORE": "database"})
    with TestClient(app) as client:
        for _ in range(3):
            assert client.post("/api/auth/demo").status_code == 201
        refused = client.post("/api/auth/demo")
        assert client.get("/health").json()["status"] == "ok"
    assert refused.status_code == 429 and int(refused.headers["retry-after"]) >= 1
