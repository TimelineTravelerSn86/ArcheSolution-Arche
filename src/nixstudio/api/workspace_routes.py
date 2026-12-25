"""Sandboxes, sessions and statistics, and the socket that shows one session."""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Iterator
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field

from arche.hosts.fastapi import Provide
from nixstudio.api.deps import RUNS_CODE, CurrentUser
from nixstudio.auth import AuthProtocol
from nixstudio.workspace import LimitError, WorkspaceProtocol

router = APIRouter(tags=["workspace"])
Service = Annotated[WorkspaceProtocol, Provide(WorkspaceProtocol)]


def member(principal: CurrentUser, workspaces: Service) -> str:
    if not workspaces.allows(principal.user.kind.value):
        raise HTTPException(403, "sign in with Google or GitHub to use a workspace")
    return principal.owner


Owner = Annotated[str, Depends(member)]


class Target(BaseModel):
    sandbox: str = "main"


class NewSandbox(Target):
    size: Literal["small", "standard", "large"] = "standard"


@contextlib.contextmanager
def answers() -> Iterator[None]:
    try:
        yield
    except KeyError:
        raise HTTPException(404, "no such sandbox or session") from None
    except LimitError as error:
        raise HTTPException(409, str(error)) from None


@router.post("/workspace/tickets", status_code=201, openapi_extra=RUNS_CODE)
async def create_ticket(owner: Owner, workspaces: Service) -> dict[str, str]:
    return {"ticket": workspaces.ticket(owner)}


@router.get("/workspace/sandboxes")
async def list_sandboxes(owner: Owner, workspaces: Service) -> list[str]:
    return await workspaces.boxes(owner)


@router.post("/workspace/sandboxes", status_code=201, openapi_extra=RUNS_CODE)
async def create_sandbox(body: NewSandbox, owner: Owner, workspaces: Service) -> NewSandbox:
    with answers():
        await workspaces.create(owner, body.sandbox, body.size)
    return body


@router.delete("/workspace/sandboxes/{name}", status_code=204, openapi_extra=RUNS_CODE)
async def delete_sandbox(name: str, owner: Owner, workspaces: Service) -> None:
    with answers():
        await workspaces.delete(owner, name)


@router.get("/workspace/sessions")
async def list_sessions(owner: Owner, workspaces: Service) -> list[dict[str, str]]:
    await workspaces.recover(owner)
    return [{"id": s.id, "sandbox": s.box} for s in workspaces.sessions(owner)]


@router.post("/workspace/sessions", status_code=201, openapi_extra=RUNS_CODE)
async def open_session(body: Target, owner: Owner, workspaces: Service) -> dict[str, str]:
    with answers():
        shell = await workspaces.open(owner, body.sandbox)
    return {"id": shell.id, "sandbox": shell.box}


@router.delete("/workspace/sessions/{sid}", status_code=204, openapi_extra=RUNS_CODE)
async def close_session(sid: str, owner: Owner, workspaces: Service) -> None:
    with answers():
        await workspaces.close(owner, sid)


@router.get("/workspace/stats")
async def stats(owner: Owner, workspaces: Service) -> list[dict[str, str]]:
    return await workspaces.stats(owner)


class FileBody(Target):
    path: str
    content: str = Field(max_length=1_000_000)


class Installable(Target):
    installable: str = "./result"


_SAVE = 'mkdir -p -- "$(dirname -- "$1")" && cat > "$1"'


@router.get("/workspace/files")
async def list_files(
    owner: Owner, workspaces: Service, path: str = ".", sandbox: str = "main"
) -> list[str]:
    with answers():
        out = await workspaces.execute(owner, sandbox, ["ls", "-1Ap", "--", path])
    return out.splitlines()


@router.get("/workspace/file")
async def read_file(
    owner: Owner, workspaces: Service, path: str, sandbox: str = "main"
) -> dict[str, str]:
    with answers():
        out = await workspaces.execute(owner, sandbox, ["cat", "--", path])
    if "\0" in out or "\ufffd" in out:
        raise HTTPException(409, "this is not a text file")
    return {"path": path, "content": out}


@router.put("/workspace/file", status_code=204, openapi_extra=RUNS_CODE)
async def write_file(body: FileBody, owner: Owner, workspaces: Service) -> None:
    command = ["sh", "-c", _SAVE, "sh", body.path]
    with answers():
        await workspaces.execute(owner, body.sandbox, command, body.content.encode())


# POST, so that another site cannot make a signed-in browser evaluate Nix code.
@router.post("/workspace/closure", openapi_extra=RUNS_CODE)
async def closure(body: Installable, owner: Owner, workspaces: Service) -> dict[str, str]:
    """``nix path-info`` of a build, as the text the closure analyser accepts."""
    command = ["nix", "path-info", "--json", "--recursive", body.installable]
    with answers():
        return {"data": await workspaces.execute(owner, body.sandbox, command)}


@router.post("/workspace/derivation", openapi_extra=RUNS_CODE)
async def derivation(body: Installable, owner: Owner, workspaces: Service) -> dict[str, str]:
    """``nix derivation show``, as the text the diff accepts."""
    command = ["nix", "derivation", "show", body.installable]
    with answers():
        return {"data": await workspaces.execute(owner, body.sandbox, command)}


@router.websocket("/workspace/terminal")
async def terminal(ws: WebSocket) -> None:
    """Show a session. Leaving only detaches: the shell and its commands keep running."""
    workspaces: WorkspaceProtocol = ws.app.state.arche.get(WorkspaceProtocol)
    auth = ws.app.state.arche.get_optional(AuthProtocol)
    try:
        if auth is not None:
            auth.check_origin("POST", ws.headers.get("origin"))
        await ws.accept()
        hello = json.loads(await asyncio.wait_for(ws.receive_text(), 10))
        owner = workspaces.redeem(hello["ticket"])
    except Exception:
        await ws.close(1008)
        return
    if owner is None:
        await ws.close(1008)
        return
    try:
        await workspaces.recover(owner)
        mine = workspaces.sessions(owner)
        if hello.get("session"):
            shell = workspaces.get(owner, str(hello["session"]))
        else:
            shell = mine[-1] if mine else await workspaces.open(owner, "main")
    except (KeyError, RuntimeError, OSError) as error:
        message = f"Could not open the session: {error}\n".replace("\n", "\r\n")
        await ws.send_bytes(message.encode())
        await ws.close(1011)
        return

    queue: asyncio.Queue[bytes] = asyncio.Queue(256)
    history = bytes(shell.history)
    shell.viewers.add(queue)  # no await since the snapshot: nothing is lost or repeated

    async def output() -> None:
        if history:
            await ws.send_bytes(history)
        while data := await queue.get():
            await ws.send_bytes(data)

    async def keys() -> None:
        while True:
            msg = json.loads(await ws.receive_text())
            if msg["type"] == "input":
                await shell.write(str(msg["data"])[:65536].encode())
            elif msg["type"] == "resize":
                shell.resize(int(msg["rows"]), int(msg["cols"]))

    tasks = [asyncio.create_task(output()), asyncio.create_task(keys())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        shell.viewers.discard(queue)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        with contextlib.suppress(RuntimeError, WebSocketDisconnect):
            await ws.close()
