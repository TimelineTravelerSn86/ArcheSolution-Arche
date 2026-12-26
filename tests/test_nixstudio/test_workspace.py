import asyncio
import contextlib
import shutil
import subprocess
import time
from concurrent import futures

import pytest
from fastapi.testclient import TestClient

from nixstudio.app import build_engine, create_app
from nixstudio.workspace import DockerSandbox, WorkspaceApi


def kill_tmux():
    if shutil.which("tmux"):
        subprocess.run(["tmux", "-L", "nixws", "kill-server"], capture_output=True)


@pytest.fixture(autouse=True)
def fresh_tmux():
    kill_tmux()
    yield
    kill_tmux()


class LocalShell:
    """Test double: plain local processes, so everything but Docker is exercised."""

    def __init__(self):
        self.made = set()

    def available(self):
        return True

    def exec_argv(self, owner, box, *flags):
        return []

    used = 0

    async def disk(self, owner, box):
        return self.used

    async def create(self, owner, box, size):
        self.made.add(box)

    async def start(self, owner, box):
        self.made.add(box)

    async def stop(self, owner, box):
        pass

    async def remove(self, owner, box):
        self.made.discard(box)

    async def boxes(self, owner):
        return list(self.made)

    async def stats(self, owner):
        return [{"sandbox": "main", "cpu": "0%"}]


def client(monkeypatch, allow="builtin"):
    monkeypatch.setenv("ARCHE_AUTH_MODE", "open")
    monkeypatch.setenv("ARCHE_WORKSPACE_ALLOW", allow)
    app = create_app(build_engine(workspace=WorkspaceApi(sandbox=LocalShell())))
    return TestClient(app, backend_options={"use_uvloop": True})  # as uvicorn runs it


@contextlib.contextmanager
def socket(api):
    # the test client cancels a handler that is still tidying up when the block ends
    cancelled = contextlib.suppress(asyncio.CancelledError, futures.CancelledError)
    with cancelled, api.websocket_connect("/api/workspace/terminal") as ws:
        yield ws


def attach(api, ws, **extra):
    ws.send_json({"ticket": api.post("/api/workspace/tickets").json()["ticket"], **extra})


def read_until(ws, text):
    seen = b""
    while text not in seen:
        seen += ws.receive_bytes()
    return seen


def test_a_command_keeps_running_after_you_leave(monkeypatch):
    with client(monkeypatch) as api:
        with socket(api) as ws:
            attach(api, ws)
            ws.send_json({"type": "input", "data": "sleep 1; echo $((6*7))later\n"})
            read_until(ws, b"later")  # the typed line is echoed
        time.sleep(1.5)
        with socket(api) as ws:
            attach(api, ws)
            read_until(ws, b"42later")
        assert len(api.get("/api/workspace/sessions").json()) == 1
        cell = api.post("/api/run", json={"kind": "bash", "code": "echo hi"}).json()
        assert cell["runner"] == "workspace" and cell["stdout"] == "hi\n", cell


def test_sandboxes_and_sessions(monkeypatch):
    with client(monkeypatch) as api:
        url = "/api/workspace"
        assert api.post(f"{url}/sandboxes", json={"sandbox": "lab"}).status_code == 201
        assert api.post(f"{url}/sandboxes", json={"sandbox": "../x"}).status_code == 409
        assert api.get(f"{url}/sandboxes").json() == ["lab", "main"]
        huge = {"sandbox": "lab", "size": "huge"}
        assert api.post(f"{url}/sandboxes", json=huge).status_code == 422
        one = api.post(f"{url}/sessions", json={"sandbox": "lab"}).json()
        two = api.post(f"{url}/sessions", json={}).json()
        assert [s["id"] for s in api.get(f"{url}/sessions").json()] == [one["id"], two["id"]]
        assert api.delete(f"{url}/sessions/{one['id']}").status_code == 204
        assert api.delete(f"{url}/sessions/{one['id']}").status_code == 404
        assert api.delete(f"{url}/sandboxes/lab").status_code == 204
        assert api.get(f"{url}/stats").json()[0]["sandbox"] == "main"


def test_other_accounts_get_no_ticket(monkeypatch):
    with client(monkeypatch, "member") as api:
        assert api.post("/api/workspace/tickets").status_code == 403


def test_the_container_is_locked_down():
    args = DockerSandbox().run_args("u1")
    assert "--privileged" not in args and "no-new-privileges" in args and "runsc" in args


def test_files_can_be_written_read_and_listed(monkeypatch, tmp_path):
    with client(monkeypatch) as api:
        url, path = "/api/workspace", str(tmp_path / "src" / "flake.nix")
        assert api.put(f"{url}/file", json={"path": path, "content": "{ }\n"}).status_code == 204
        assert api.get(f"{url}/file", params={"path": path}).json()["content"] == "{ }\n"
        listed = api.get(f"{url}/files", params={"path": str(tmp_path / "src")})
        assert listed.json() == ["flake.nix"]
        assert api.get(f"{url}/file", params={"path": path + ".no"}).status_code == 409


def test_erasing_an_owner_removes_their_sandboxes():
    sandbox = LocalShell()
    service = WorkspaceApi(sandbox=sandbox).service

    async def go():
        await service.create("u1", "lab")
        return await service.purge("u1")

    assert asyncio.run(go()) == 1 and not sandbox.made


def test_a_size_is_set_on_a_new_sandbox_and_changed_on_an_old_one():
    sandbox, calls, missing = DockerSandbox(), [], [1, 0]

    async def docker(*args):
        calls.append(args)
        return (missing.pop(0) if args[0] == "container" else 0), ""

    sandbox._docker = docker
    asyncio.run(sandbox.create("u1", "lab", "large"))
    asyncio.run(sandbox.create("u1", "lab", "small"))
    calls = [c for c in calls if c[0] != "network"]
    assert calls[1][0] == "create" and "4g" in calls[1] and "-d" not in calls[1]
    assert calls[3][:3] == ("update", "--memory", "1g")


def test_a_sandbox_over_its_disk_limit_is_warned_then_closed():
    sandbox = LocalShell()
    service = WorkspaceApi(sandbox=sandbox).service

    async def go():
        shell = await service.open("u1", "main")
        sandbox.used = 11 * 2**30
        await service.check_disk()
        assert shell.id in service.shells and ("u1", "main") in service.over
        sandbox.used = 20 * 2**30
        await service.check_disk()
        assert shell.id not in service.shells

    asyncio.run(go())


def test_sandboxes_get_their_own_network():
    sandbox, calls = DockerSandbox(), []

    async def docker(*args):
        calls.append(args)
        return (1 if args[:2] == ("network", "inspect") else 0), ""

    sandbox._docker = docker
    asyncio.run(sandbox.network())
    assert "com.docker.network.bridge.enable_icc=false" in calls[1]
    assert {"nixws", "--dns"} <= set(sandbox.run_args("u1"))


def test_a_started_sandbox_is_given_a_resolver_it_can_reach():
    sandbox, calls = DockerSandbox(), []

    async def docker(*args):
        calls.append(args)
        return 0, "true"

    sandbox._docker = docker
    asyncio.run(sandbox.start("u1", "main"))
    resolver = next(c for c in calls if "/etc/resolv.conf" in str(c))
    assert resolver[0] == "exec" and resolver[-1] == "1.1.1.1"


@pytest.mark.skipif(not shutil.which("tmux"), reason="needs tmux")
def test_a_running_command_survives_a_server_restart(monkeypatch):
    with client(monkeypatch) as api:
        with socket(api) as ws:
            attach(api, ws)
            for _ in range(100):  # typing before tmux is up would not reach it
                if subprocess.run(["tmux", "-L", "nixws", "ls"], capture_output=True).stdout:
                    break
                time.sleep(0.1)
            time.sleep(0.5)
            ws.send_json({"type": "input", "data": "sleep 3; echo $((6*7))alive\n"})
            read_until(ws, b"alive")
        before = api.get("/api/workspace/sessions").json()
    time.sleep(3.5)
    with client(monkeypatch) as api:  # a new server
        assert api.get("/api/workspace/sessions").json() == before
        with socket(api) as ws:
            attach(api, ws, session=before[0]["id"])
            read_until(ws, b"42alive")


@pytest.mark.skipif(not shutil.which("tmux"), reason="needs tmux")
def test_a_cell_does_not_stop_a_sandbox_that_still_has_sessions():
    subprocess.run(["tmux", "-L", "nixws", "new-session", "-d", "-s", "nixws-old"], check=True)
    sandbox, stopped = LocalShell(), []

    async def stop(owner, box):
        stopped.append(box)

    sandbox.stop = stop
    service = WorkspaceApi(sandbox=sandbox).service

    async def go():
        await service.enter("u1", "main")
        await service.leave("u1", "main")

    asyncio.run(go())
    assert not stopped


def test_bash_cells_remember_earlier_cells(monkeypatch, tmp_path):
    with client(monkeypatch) as api:

        def run(code):
            return api.post("/api/run", json={"kind": "bash", "code": code}).json()["stdout"]

        run(f"HELLO=HI; greet() {{ echo yo; }}; export E=1; cd {tmp_path}")
        assert run("echo $HELLO $E; greet; pwd; echo $1") == f"HI 1\nyo\n{tmp_path}\n\n"


def test_tmux_setup_is_detached_so_closing_a_tab_cannot_stop_it():
    sandbox, calls = DockerSandbox(), []

    async def docker(*args):
        calls.append(args)
        return 0, "true"

    sandbox._docker = docker
    asyncio.run(sandbox.start("u1", "main"))
    assert calls[-1][:2] == ("exec", "-d") and "nixpkgs#tmux" in calls[-1][-1]
