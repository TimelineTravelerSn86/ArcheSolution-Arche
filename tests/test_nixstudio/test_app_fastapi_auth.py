"""Sign-in through real FastAPI. Skipped unless fastapi and httpx are installed
(``uv sync`` installs them). The identity provider is a fake: nothing here needs a network."""

from urllib.parse import parse_qs, urlsplit

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from auth_fakes import FakeProvider, providers_of
from fastapi.testclient import TestClient

from arche.settings import EnvSource, SettingsApi
from nixstudio.app import build_engine, create_app
from nixstudio.auth import AuthApi

FRONT = "http://localhost:5173"
EVIL = {"Origin": "https://evil.example"}
PROTECTED = [
    "/api/notebooks",
    "/api/runner",
    "/api/closures/status",
    "/api/diff/status",
    "/api/catalog",
    "/api/terminal/sessions",
    "/api/auth/me",
    "/api/auth/sessions",
]


def make_app(env=None, provider=None):
    environ = {
        "ARCHE_LOG_CONSOLE": "false",
        "ARCHE_RUNNER_MODE": "simulated",
        "ARCHE_DB_PATH": ":memory:",
        **(env or {}),
    }
    provider = provider or FakeProvider()
    auth = AuthApi(providers=providers_of(provider))
    engine = build_engine(SettingsApi(sources=[EnvSource(environ=environ)]), auth=auth)
    return create_app(engine), provider


def demo(client):
    response = client.post("/api/auth/demo")
    assert response.status_code == 201, response.text
    return response.json()


# -- who can reach what -------------------------------------------------------------------
@pytest.mark.parametrize("path", PROTECTED)
def test_everything_but_sign_in_needs_a_session(path):
    app, _ = make_app()
    with TestClient(app) as client:
        response = client.get(path)
    assert response.status_code == 401 and response.json() == {"detail": "sign in to continue"}


def test_running_code_needs_a_session_too():
    app, _ = make_app()
    with TestClient(app) as client:
        for method, path, body in (
            ("post", "/api/run", {"code": "1 + 1"}),
            ("post", "/api/run/stream", {"code": "1"}),
            ("post", "/api/closures", {"path": "sample:hello"}),
            ("post", "/api/notebooks", {"title": "x"}),
        ):
            assert getattr(client, method)(path, json=body).status_code == 401


def test_health_the_documentation_and_the_ways_to_sign_in_are_public():
    app, _ = make_app()
    with TestClient(app) as client:
        assert (
            client.get("/health").status_code == 200
            and client.get("/health/live").status_code == 200
        )
        assert client.get("/openapi.json").status_code == 200
        providers = client.get("/api/auth/providers").json()
    assert providers["mode"] == "required" and providers["demo"]["enabled"] is True
    assert providers["providers"] == [
        {"id": "fake", "label": "Fake", "login_url": "http://localhost:8000/api/auth/login/fake"}
    ]


def test_health_includes_auth():
    app, _ = make_app()
    with TestClient(app) as client:
        component = client.get("/health").json()["components"]["nixstudio.auth"]
    assert component["status"] == "ok" and component["data"]["providers"] == ["fake"]


# -- demo accounts ------------------------------------------------------------------------
def test_a_demo_account_signs_in_and_can_use_the_api():
    app, _ = make_app()
    with TestClient(app) as client:
        body = demo(client)
        assert body["user"]["kind"] == "demo" and body["user"]["id"].startswith("demo-")
        assert client.get("/api/notebooks").status_code == 200
        made = client.post("/api/notebooks", json={"title": "Mine"})
        assert made.status_code == 201
        me = client.get("/api/auth/me").json()
    assert (
        me["user"]["id"] == body["user"]["id"]
        and me["session"]["current"] is True
        and me["mode"] == "required"
    )


def test_the_session_cookie_is_http_only_and_lax():
    app, _ = make_app()
    with TestClient(app) as client:
        header = client.post("/api/auth/demo").headers["set-cookie"].lower()
    assert "nixstudio_session=" in header and "httponly" in header and "samesite=lax" in header
    assert "path=/" in header and "secure" not in header and "max-age=86400" in header


def test_the_cookie_is_secure_when_the_api_is_https():
    app, _ = make_app({"ARCHE_AUTH_PUBLIC_URL": "https://api.example.com"})
    with TestClient(app, base_url="https://api.example.com") as client:
        header = client.post("/api/auth/demo").headers["set-cookie"].lower()
    assert "secure" in header


def test_each_visitor_has_their_own_notebooks():
    app, _ = make_app()
    with TestClient(app) as first, TestClient(app) as second:
        demo(first)
        demo(second)
        first.post("/api/notebooks", json={"title": "Private"})
        assert first.get("/api/notebooks").json()["total"] == 1
        assert second.get("/api/notebooks").json()["total"] == 0


def test_demo_accounts_can_be_switched_off_and_limited():
    app, _ = make_app({"ARCHE_AUTH_DEMO_ENABLED": "false"})
    with TestClient(app) as client:
        assert client.post("/api/auth/demo").status_code == 403
    app, _ = make_app({"ARCHE_AUTH_DEMO_MAX_ACCOUNTS": "1"})
    with TestClient(app) as one, TestClient(app) as two:
        assert one.post("/api/auth/demo").status_code == 201
        assert two.post("/api/auth/demo").status_code == 503


# -- signing in with a provider -----------------------------------------------------------
def test_the_whole_provider_flow_opens_a_session_and_returns_to_the_front_end():
    app, provider = make_app()
    with TestClient(app) as client:
        begun = client.get(
            "/api/auth/login/fake", params={"redirect": "/notebooks/1"}, follow_redirects=False
        )
        assert begun.status_code == 302 and begun.headers["location"].startswith(
            "https://idp.example/authorize"
        )
        state = parse_qs(urlsplit(begun.headers["location"]).query)["state"][0]
        assert state == provider.state
        done = client.get(
            "/api/auth/callback/fake",
            params={"code": "abc", "state": state},
            follow_redirects=False,
        )
        assert done.status_code == 303 and done.headers["location"] == FRONT + "/notebooks/1"
        assert client.get("/api/notebooks").status_code == 200
        me = client.get("/api/auth/me").json()
    assert (me["user"]["kind"], me["user"]["name"], me["user"]["email"]) == (
        "member",
        "Ada Lovelace",
        "ada@example.org",
    )


def test_a_sign_in_cannot_be_finished_twice_or_from_another_browser():
    app, provider = make_app()
    with TestClient(app) as client, TestClient(app) as stranger:
        client.get("/api/auth/login/fake", follow_redirects=False)
        state = provider.state
        # a different browser has the state but not the cookie kept in the first one
        denied = stranger.get(
            "/api/auth/callback/fake", params={"code": "c", "state": state}, follow_redirects=False
        )
        assert denied.headers["location"] == f"{FRONT}?auth_error=invalid"
        assert stranger.get("/api/notebooks").status_code == 401
        # the attempt used the sign-in up: even the right browser cannot finish it now
        again = client.get(
            "/api/auth/callback/fake", params={"code": "c", "state": state}, follow_redirects=False
        )
        assert again.headers["location"] == f"{FRONT}?auth_error=invalid"
        assert client.get("/api/notebooks").status_code == 401


def test_a_refusal_at_the_provider_comes_back_as_denied():
    app, _ = make_app()
    with TestClient(app) as client:
        client.get("/api/auth/login/fake", follow_redirects=False)
        back = client.get(
            "/api/auth/callback/fake", params={"error": "access_denied"}, follow_redirects=False
        )
    assert back.status_code == 303 and back.headers["location"] == f"{FRONT}?auth_error=denied"


def test_an_unknown_provider_is_404_and_a_redirect_to_another_site_is_ignored():
    app, provider = make_app()
    with TestClient(app) as client:
        assert client.get("/api/auth/login/myspace", follow_redirects=False).status_code == 404
        client.get(
            "/api/auth/login/fake",
            params={"redirect": "https://evil.example/x"},
            follow_redirects=False,
        )
        done = client.get(
            "/api/auth/callback/fake",
            params={"code": "c", "state": provider.state},
            follow_redirects=False,
        )
    assert done.headers["location"] == FRONT


# -- signing out, sessions and deleting the account ---------------------------------------
def test_signing_out_ends_the_session():
    app, _ = make_app()
    with TestClient(app) as client:
        demo(client)
        assert client.post("/api/auth/logout").status_code == 204
        assert client.get("/api/notebooks").status_code == 401
        assert client.post("/api/auth/logout").status_code == 204  # fine with no session


def test_sessions_can_be_listed_and_ended():
    app, provider = make_app()
    with TestClient(app) as laptop, TestClient(app) as phone:
        for client in (laptop, phone):
            client.get("/api/auth/login/fake", follow_redirects=False)
            client.get(
                "/api/auth/callback/fake",
                params={"code": "c", "state": provider.state},
                follow_redirects=False,
            )
        listing = laptop.get("/api/auth/sessions").json()
        assert len(listing) == 2 and sum(s["current"] for s in listing) == 1
        other = next(s["id"] for s in listing if not s["current"])
        assert laptop.delete(f"/api/auth/sessions/{other}").status_code == 204
        assert (
            phone.get("/api/notebooks").status_code == 401
            and laptop.get("/api/notebooks").status_code == 200
        )
        assert laptop.delete(f"/api/auth/sessions/{other}").status_code == 404


def test_deleting_the_account_erases_everything_and_ends_the_session():
    app, _ = make_app()
    with TestClient(app) as client:
        demo(client)
        client.post("/api/notebooks", json={"title": "One"})
        assert client.post("/api/terminal/sessions", json={}).status_code == 201
        gone = client.delete("/api/auth/me")
        assert gone.status_code == 200 and gone.json()["erased"]["notebooks"] == 1
        assert client.get("/api/notebooks").status_code == 401


# -- open mode ----------------------------------------------------------------------------
def test_in_open_mode_nobody_has_to_sign_in():
    app, _ = make_app({"ARCHE_AUTH_MODE": "open"})
    with TestClient(app) as client:
        assert client.get("/api/notebooks").status_code == 200
        me = client.get("/api/auth/me").json()
        assert (me["user"]["id"], me["user"]["kind"], me["session"], me["mode"]) == (
            "demo",
            "builtin",
            None,
            "open",
        )
        assert client.post("/api/run", json={"code": "1 + 1"}).status_code == 200
        demo(client)  # a person who does sign in is themselves, not the shared owner
        assert client.get("/api/auth/me").json()["user"]["id"] != "demo"


# -- browsers and other sites -------------------------------------------------------------
def test_another_site_cannot_make_a_browser_change_things_even_in_open_mode():
    app, _ = make_app({"ARCHE_AUTH_MODE": "open"})
    with TestClient(app) as client:
        assert client.post("/api/run", json={"code": "1 + 1"}, headers=EVIL).status_code == 403
        assert client.post("/api/auth/demo", headers=EVIL).status_code == 403
        assert client.post("/api/notebooks", json={}, headers=EVIL).status_code == 403
        assert (
            client.post("/api/run", json={"code": "1 + 1"}, headers={"Origin": FRONT}).status_code
            == 200
        )
        assert (
            client.get("/api/notebooks", headers=EVIL).status_code == 200
        )  # reading is not an attack


def test_the_front_end_may_call_with_its_cookie_and_other_sites_may_not():
    app, _ = make_app()
    ask = {
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type",
    }
    with TestClient(app) as client:
        allowed = client.options("/api/notebooks", headers={"Origin": FRONT, **ask})
        assert allowed.status_code == 200
        assert allowed.headers["access-control-allow-origin"] == FRONT
        assert allowed.headers["access-control-allow-credentials"] == "true"
        refused = client.options("/api/notebooks", headers={**EVIL, **ask})
        assert "access-control-allow-origin" not in refused.headers
        answer = client.get("/health", headers={"Origin": FRONT})
        assert answer.headers["access-control-allow-origin"] == FRONT
        assert "x-current-revision" in answer.headers["access-control-expose-headers"].lower()


def test_the_loopback_twin_of_the_front_end_is_allowed_too():
    app, _ = make_app()
    with TestClient(app) as client:
        response = client.get("/health", headers={"Origin": "http://127.0.0.1:5173"})
    assert response.headers["access-control-allow-origin"] == "http://127.0.0.1:5173"
