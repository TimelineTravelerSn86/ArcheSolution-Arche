"""The whole app through real FastAPI. Skipped unless fastapi and httpx are installed
(``uv sync`` installs them: fastapi comes with the ``api`` extra, httpx with the dev group)."""

import time

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

from arche.engine import EngineState
from arche.pool import PoolProtocol
from arche.settings import EnvSource, SettingsApi
from nixstudio.app import build_engine, create_app
from nixstudio.runner import (
    RunnerBusyError,
    RunnerDisabledError,
    RunnerProtocol,
    RunnerUnavailableError,
    RunRejectedError,
)


def make_app(env=None, **runner_kwargs):
    environ = {
        "ARCHE_LOG_CONSOLE": "false",
        "ARCHE_RUNNER_MODE": "simulated",
        "ARCHE_DB_PATH": ":memory:",  # never write a state/ folder from a test
        "ARCHE_AUTH_MODE": "open",  # these tests are about the API, not sign-in
        **(env or {}),
    }
    engine = build_engine(SettingsApi(sources=[EnvSource(environ=environ)]), **runner_kwargs)
    return create_app(engine), engine


# -- ops ----------------------------------------------------------------------------------
def test_health_reports_the_engine_and_every_extension():
    app, engine = make_app()
    with TestClient(app) as client:
        response = client.get("/health")
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "ok" and body["state"] == "started"
        assert set(body["components"]) == {
            "arche.settings",
            "arche.logging",
            "arche.pool",
            "arche.ext.database",
            "arche.telemetry",
            "arche.limits",
            "nixstudio.runner",
            "nixstudio.scope",
            "nixstudio.notebooks",
            "nixstudio.nix",
            "nixstudio.closure",
            "nixstudio.diff",
            "nixstudio.catalog",
            "nixstudio.terminal",
            "nixstudio.workspace",
            "nixstudio.auth",
        }
        assert client.get("/health/live").json() == {"status": "ok"}


def test_the_engine_is_started_and_stopped_with_the_app():
    app, engine = make_app()
    assert engine.state is EngineState.WIRED  # wired when the app is created
    with TestClient(app):
        assert engine.state is EngineState.STARTED
    assert engine.state is EngineState.STOPPED


def test_every_response_carries_a_request_id_and_a_clients_own_is_echoed():
    app, _ = make_app()
    with TestClient(app) as client:
        generated = client.get("/health/live").headers["x-request-id"]
        assert len(generated) >= 16
        echoed = client.get("/health/live", headers={"X-Request-ID": "trace-42"})
        assert echoed.headers["x-request-id"] == "trace-42"
        replaced = client.get("/health/live", headers={"X-Request-ID": "bad id with spaces"})
        assert replaced.headers["x-request-id"] != "bad id with spaces"


def test_the_openapi_document_lists_the_routes():
    app, _ = make_app()
    with TestClient(app) as client:
        paths = client.get("/openapi.json").json()["paths"]
    assert {"/health", "/health/live", "/api/run", "/api/runner"} <= set(paths)


# -- running cells ------------------------------------------------------------------------
def test_a_cell_runs_and_comes_back_with_output_and_telemetry():
    app, _ = make_app()
    with TestClient(app) as client:
        response = client.post("/api/run", json={"code": "1 + 1"})
    assert response.status_code == 200
    body = response.json()
    assert body["stdout"] == "2\n" and body["stderr"] == "" and body["exit_code"] == 0
    assert body["ok"] is True and body["runner"] == "simulated" and body["timed_out"] is False
    assert body["duration_ms"] >= 0 and "<code>" in body["command"]


def test_a_failing_cell_is_still_a_200_with_ok_false():
    app, _ = make_app()
    with TestClient(app) as client:
        response = client.post("/api/run", json={"code": "this is not in the prepared table"})
    body = response.json()
    assert response.status_code == 200 and body["ok"] is False and body["exit_code"] == 1
    assert "simulated runner" in body["stderr"]


def test_options_are_passed_through():
    app, _ = make_app()
    with TestClient(app) as client:
        response = client.post(
            "/api/run",
            json={
                "code": "builtins.attrNames { a = 1; b = 2; }",
                "kind": "nix",
                "mode": "eval",
                "json_output": False,
                "timeout": 5,
            },
        )
    assert response.json()["stdout"] == '[ "a" "b" ]\n'


def test_bash_cells_are_simulated_unless_real_bash_is_enabled():
    app, _ = make_app()
    with TestClient(app) as client:
        response = client.post("/api/run", json={"code": "echo hello", "kind": "bash"})
    assert response.json()["stdout"] == "hello\n" and response.json()["runner"] == "simulated"


def test_real_bash_runs_when_enabled():
    app, _ = make_app(
        {
            "ARCHE_RUNNER_MODE": "auto",
            "ARCHE_RUNNER_BASH_ENABLED": "true",
            "ARCHE_RUNNER_SANDBOX": "none",
        }
    )
    with TestClient(app) as client:
        response = client.post("/api/run", json={"code": "echo $((6*7))", "kind": "bash"})
    assert response.json()["stdout"].strip() == "42" and response.json()["runner"] == "subprocess"


def test_the_pool_does_the_work_on_the_apps_own_event_loop():
    app, engine = make_app()
    with TestClient(app) as client:
        client.post("/api/run", json={"code": "1 + 1"})
        pool = engine.get(PoolProtocol)
        for _ in range(200):
            if pool.stats().succeeded >= 1:
                break
            time.sleep(0.01)
        assert pool.stats().succeeded >= 1
        assert [t.name for t in pool.history()][:1] == ["cell:nix"]


def test_runner_status_endpoint():
    app, _ = make_app({"ARCHE_RUNNER_CONCURRENCY": "3"})
    with TestClient(app) as client:
        body = client.get("/api/runner").json()
    assert body["mode"] == "simulated" and body["concurrency"] == 3
    assert body["bash_enabled"] is False and body["active"] == 0


# -- validation and error mapping ---------------------------------------------------------
@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"code": ""},
        {"code": "1", "kind": "python"},
        {"code": "1", "mode": "build"},
        {"code": "1", "timeout": 0},
        {"code": "1", "timeout": -3},
        {"code": 5},
    ],
)
def test_malformed_requests_are_rejected_by_validation(payload):
    app, _ = make_app()
    with TestClient(app) as client:
        assert client.post("/api/run", json=payload).status_code == 422


def test_an_oversized_cell_is_rejected_with_the_limit_in_the_message():
    app, _ = make_app({"ARCHE_RUNNER_MAX_CODE_BYTES": "100"})
    with TestClient(app) as client:
        response = client.post("/api/run", json={"code": "x" * 101})
    assert response.status_code == 422 and "the limit is 100" in response.json()["detail"]


class Raising:
    """A stand-in runner that fails the way the real one can."""

    def __init__(self, error):
        self.error = error

    async def run(self, request):
        raise self.error

    def status(self):
        raise self.error


@pytest.mark.parametrize(
    "error,status",
    [
        (RunRejectedError("the cell is empty"), 422),
        (RunnerDisabledError("bash cells are disabled"), 403),
        (RunnerBusyError("too many cells are running"), 429),
        (RunnerUnavailableError("nix is not installed"), 503),
    ],
)
def test_runner_errors_become_the_right_http_status_with_their_message(error, status):
    app, engine = make_app()
    with TestClient(app) as client, engine.override(RunnerProtocol, Raising(error)):
        response = client.post("/api/run", json={"code": "1"})
    assert response.status_code == status and response.json()["detail"] == str(error)
    assert ("retry-after" in response.headers) == (status == 429)


def test_overriding_a_service_swaps_it_for_requests_and_restores_it_afterwards():
    class Fixed:
        async def run(self, request):
            from nixstudio.runner import Execution

            return Execution("fake", "fake", stdout="from the fake\n", exit_code=0)

        def status(self):
            raise NotImplementedError

    app, engine = make_app()
    with TestClient(app) as client:
        with engine.override(RunnerProtocol, Fixed()):
            assert client.post("/api/run", json={"code": "1 + 1"}).json()["runner"] == "fake"
        assert client.post("/api/run", json={"code": "1 + 1"}).json()["runner"] == "simulated"


def test_health_degrades_when_real_nix_is_wanted_but_missing():
    app, _ = make_app(
        {
            "ARCHE_RUNNER_MODE": "subprocess",
            "ARCHE_RUNNER_NIX_INSTANTIATE": "definitely-not-installed-xyz",
        }
    )
    with TestClient(app) as client:
        response = client.get("/health")
    assert response.status_code == 503 and response.json()["status"] == "down"
    assert "not found" in response.json()["components"]["nixstudio.runner"]["detail"]
