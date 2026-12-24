"""Terminal routes: a one-time ticket, then a PTY over a WebSocket."""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import json
import os
import pty
import struct
import sys
import termios
from typing import Annotated

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect

from arche.hosts.fastapi import Provide
from nixstudio.api.deps import RUNS_CODE, CurrentUser
from nixstudio.auth import AuthProtocol
from nixstudio.workspace import WorkspaceProtocol

router = APIRouter(tags=["workspace"])
Service = Annotated[WorkspaceProtocol, Provide(WorkspaceProtocol)]

# Runs in the child once the PTY is its stdio; uvloop calls preexec_fn before that.
_LOGIN = "import os, sys; os.login_tty(0); os.execvp(sys.argv[1], sys.argv[1:])"


@router.post("/workspace/tickets", status_code=201, openapi_extra=RUNS_CODE)
async def create_ticket(principal: CurrentUser, workspaces: Service) -> dict[str, str]:
    if not workspaces.allows(principal.user.kind.value):
        raise HTTPException(403, "sign in with Google or GitHub to use a workspace")
    return {"ticket": workspaces.ticket(principal.owner)}


def _write(fd: int, data: bytes) -> None:
    while data:
        data = data[os.write(fd, data) :]


async def _output(fd: int, ws: WebSocket) -> None:
    loop = asyncio.get_running_loop()
    while True:
        ready = loop.create_future()
        loop.add_reader(fd, lambda f=ready: f.done() or f.set_result(None))
        try:
            await ready
        finally:
            loop.remove_reader(fd)
        try:
            data = os.read(fd, 65536)
        except OSError:  # the shell has exited
            return
        if not data:
            return
        await ws.send_bytes(data)


async def _input(fd: int, ws: WebSocket, idle: int) -> None:
    while True:
        msg = json.loads(await asyncio.wait_for(ws.receive_text(), idle))
        if msg["type"] == "input":
            await asyncio.to_thread(_write, fd, str(msg["data"])[:65536].encode())
        elif msg["type"] == "resize":
            size = (max(1, min(int(msg[k]), 500)) for k in ("rows", "cols"))
            fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", *size, 0, 0))


@router.websocket("/workspace/terminal")
async def terminal(ws: WebSocket) -> None:
    auth = ws.app.state.arche.get_optional(AuthProtocol)
    workspaces = ws.app.state.arche.get(WorkspaceProtocol)
    try:
        if auth is not None:
            auth.check_origin("POST", ws.headers.get("origin"))
        await ws.accept()
        owner = workspaces.redeem(
            json.loads(await asyncio.wait_for(ws.receive_text(), 10))["ticket"]
        )
    except Exception:
        await ws.close(1008)
        return
    if owner is None:
        await ws.close(1008)
        return
    try:
        argv = await workspaces.enter(owner)
    except (RuntimeError, OSError) as error:
        await ws.send_bytes(f"Could not start your workspace: {error}\r\n".encode())
        await ws.close(1011)
        return
    master, slave = pty.openpty()
    process, tasks = None, []
    try:
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-c", _LOGIN, *argv, stdin=slave, stdout=slave, stderr=slave
        )
        os.close(slave)
        slave = -1
        tasks = [
            asyncio.create_task(_output(master, ws)),
            asyncio.create_task(_input(master, ws, workspaces.config.idle)),
        ]
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if process and process.returncode is None:
            process.kill()
            await process.wait()
        for fd in (master, slave):
            if fd >= 0:
                os.close(fd)
        await workspaces.leave(owner)
        with contextlib.suppress(RuntimeError, WebSocketDisconnect):
            await ws.close()
