"""A client that goes away mid-run must cancel the run and kill the process.

Needs a real server: Starlette's TestClient buffers a whole response, so it cannot show a
disconnect. This starts uvicorn on a free local port in a thread and talks to it with httpx.
Skipped when fastapi, uvicorn, httpx or bash are missing.
"""

import json
import os
import shutil
import socket
import threading
import time

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
uvicorn = pytest.importorskip("uvicorn")

import httpx  # noqa: E402

from arche.settings import EnvSource, SettingsApi  # noqa: E402
from nixstudio.app import build_engine, create_app  # noqa: E402

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(shutil.which("bash") is None, reason="bash is not installed"),
]


class ThreadedServer(uvicorn.Server):
    def install_signal_handlers(self):  # only the main thread may; this runs in another
        pass


@pytest.fixture
def server():
    environ = {
        "ARCHE_LOG_CONSOLE": "false",
        "ARCHE_DB_PATH": ":memory:",
        "ARCHE_AUTH_MODE": "open",  # these tests are about the API, not sign-in
        "ARCHE_RUNNER_MODE": "subprocess",
        "ARCHE_RUNNER_BASH_ENABLED": "true",
    }
    app = create_app(build_engine(SettingsApi(sources=[EnvSource(environ=environ)])))
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    instance = ThreadedServer(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=instance.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not instance.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert instance.started, "the server did not start"
    yield f"http://127.0.0.1:{port}"
    instance.should_exit = True
    thread.join(15)


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def wait_until(condition, seconds=8.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.1)
    return condition()


def test_output_arrives_live_over_a_real_connection(server):
    body = {"code": "echo first; sleep 1; echo second", "kind": "bash"}
    arrivals = []
    started = time.monotonic()
    with httpx.stream("POST", f"{server}/api/run/stream", json=body, timeout=20) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        for line in response.iter_lines():
            if line.startswith("data: ") and '"stream"' in line:
                arrivals.append((time.monotonic() - started, json.loads(line[6:])["text"]))
    assert [text for _, text in arrivals] == ["first\n", "second\n"]
    assert arrivals[0][0] < 0.9 < arrivals[1][0]  # "first" did not wait for the end of the run


def test_a_client_that_disconnects_cancels_the_run_and_kills_the_process(server):
    body = {"code": "echo $$; sleep 60", "kind": "bash"}
    pid = None
    with httpx.stream("POST", f"{server}/api/run/stream", json=body, timeout=20) as response:
        for line in response.iter_lines():
            if line.startswith("data: ") and '"stream"' in line:
                pid = int(json.loads(line[6:])["text"])
                break
        assert pid is not None and alive(pid)
    # leaving the `with` closed the connection
    assert wait_until(lambda: not alive(pid)), "the process outlived its client"
    status = httpx.get(f"{server}/api/runner", timeout=10).json()
    assert wait_until(
        lambda: httpx.get(f"{server}/api/runner", timeout=10).json()["active"] == 0
    ), status


def test_a_refusal_is_a_normal_http_error_not_a_stream(server):
    response = httpx.post(
        f"{server}/api/run/stream", json={"code": "  ", "kind": "bash"}, timeout=10
    )
    assert response.status_code == 422 and "empty" in response.json()["detail"]
