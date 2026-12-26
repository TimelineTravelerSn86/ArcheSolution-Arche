from fastapi.testclient import TestClient

from nixstudio.app import build_engine, create_app
from nixstudio.notebooks.nix import compose, defines
from nixstudio.workspace import WorkspaceApi

REV = "a" * 40


class Echo:
    """Test double: prints the command a cell would run."""

    def available(self):
        return True

    def exec_argv(self, owner, box, *flags):
        return ["echo"]

    async def start(self, owner, box):
        pass

    async def stop(self, owner, box):
        pass

    async def boxes(self, owner):
        return []


def test_definitions_are_told_apart_from_expressions():
    assert defines("# note\nx = 1;") and defines("inherit (pkgs) hello;")
    assert not defines("x == 1") and not defines("{ x = 1; }") and not defines("let x = 1; in x")


def test_every_definition_is_in_scope_whatever_the_order():
    cells = ["x + y", f"# nixpkgs: {REV}\ny = 2", "x = 1; # one"]
    code = compose("x + y", cells)
    assert code.startswith(f"# nixpkgs: {REV}\nlet\n") and code.endswith("in\n(\nx + y\n)")
    assert "y = 2\n;" in code and "x = 1; # one" in code
    assert compose("1 + 1", ["1 + 1"]) == "1 + 1"


def test_a_notebook_cell_runs_with_the_shared_definitions_and_the_lock(monkeypatch):
    monkeypatch.setenv("ARCHE_AUTH_MODE", "open")
    monkeypatch.setenv("ARCHE_WORKSPACE_ALLOW", "builtin")
    with TestClient(create_app(build_engine(workspace=WorkspaceApi(sandbox=Echo())))) as api:
        nid = api.post("/api/notebooks", json={"title": "t"}).json()["id"]
        cells = f"/api/notebooks/{nid}/cells"
        api.post(cells, json={"kind": "nix", "source": f"# nixpkgs: {REV}\nsix = 6;"})
        made = api.post(cells, json={"kind": "nix", "source": "six * 7"}).json()
        cid = made.get("id") or made["cell"]["id"]
        out = str(api.post(f"{cells}/{cid}/run", json={}).json())
        assert f"nixpkgs/archive/{REV}.tar.gz" in out and "let" in out and "six * 7" in out
