import contextlib

from fastapi.testclient import TestClient

from nixstudio.app import build_engine, create_app
from nixstudio.workspace import DockerSandbox, WorkspaceApi


class LocalShell:
    """Test double: plain local processes, so everything but Docker is exercised."""

    def available(self):
        return True

    def exec_argv(self, owner):
        return []

    async def start(self, owner):
        return ["bash", "--norc"]

    async def stop(self, owner):
        pass


def client(monkeypatch, allow="builtin"):
    monkeypatch.setenv("ARCHE_AUTH_MODE", "open")
    monkeypatch.setenv("ARCHE_WORKSPACE_ALLOW", allow)
    app = create_app(build_engine(workspace=WorkspaceApi(sandbox=LocalShell())))
    return TestClient(app, backend_options={"use_uvloop": True})


def test_terminal_and_cells_share_one_workspace(monkeypatch, tmp_path):
    with client(monkeypatch) as api:
        ticket = api.post("/api/workspace/tickets").json()["ticket"]
        with api.websocket_connect("/api/workspace/terminal") as ws:
            ws.send_json({"ticket": ticket})
            ws.send_json({"type": "input", "data": f"echo hi > {tmp_path}/f; echo $((6*7))ok\n"})
            seen = b""
            while b"42ok" not in seen:
                seen += ws.receive_bytes()
            cell = api.post("/api/run", json={"kind": "bash", "code": f"cat {tmp_path}/f"}).json()
            ws.send_json({"type": "input", "data": "exit\n"})
            with contextlib.suppress(Exception):
                while True:
                    ws.receive_bytes()
        assert cell["runner"] == "workspace" and cell["stdout"] == "hi\n", cell


def test_other_accounts_get_no_ticket(monkeypatch):
    with client(monkeypatch, "member") as api:
        assert api.post("/api/workspace/tickets").status_code == 403


def test_the_container_is_locked_down():
    args = DockerSandbox().run_args("u1")
    assert "--privileged" not in args and "no-new-privileges" in args and "runsc" in args
