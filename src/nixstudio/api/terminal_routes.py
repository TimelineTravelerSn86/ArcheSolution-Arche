"""The terminal routes: open a simulated NixOS terminal and type commands into it.

Thin on purpose. A mistake in a typed line (an unknown command, a syntax error) is *not* an HTTP
error: it is the answer's ``stderr`` and ``exit_code``, as in a real terminal. HTTP errors are
for the session itself: no such session, too many, one busy, or a line that cannot be accepted.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query, Response

from arche.hosts.fastapi import Provide
from nixstudio.api.deps import RUNS_CODE, Owner
from nixstudio.api.limits import rate_limited
from nixstudio.api.openapi import Responses
from nixstudio.api.schemas import (
    CommandOut,
    ExecIn,
    HistoryEntryOut,
    OpenIn,
    SessionOut,
    TerminalStatusOut,
    TurnOut,
)
from nixstudio.terminal import TerminalProtocol

router = APIRouter(tags=["terminal"])

Service = Annotated[TerminalProtocol, Provide(TerminalProtocol)]
_NOT_FOUND: Responses = {404: {"description": "No such session (it may have expired)."}}


@router.get("/terminal/sessions", response_model=list[SessionOut], summary="Your open terminals")
async def list_sessions(service: Service, owner: Owner) -> list[dict[str, Any]]:
    return [session.to_dict() for session in service.sessions(owner)]


@router.post(
    "/terminal/sessions",
    response_model=SessionOut,
    status_code=201,
    summary="Open a terminal",
    responses={
        422: {"description": "The host name is not a plain name."},
        429: {"description": "You already have the most terminals allowed."},
    },
)
async def open_session(
    service: Service, owner: Owner, body: OpenIn | None = None
) -> dict[str, Any]:
    """A fresh simulated machine: a home directory, a profile, a system configuration and the
    packages of the simulated store. Nothing it does touches the real computer."""
    return service.open(owner, hostname=body.hostname if body else None).to_dict()


@router.get(
    "/terminal/sessions/{session_id}",
    response_model=SessionOut,
    summary="One terminal: its prompt, directory and mode",
    responses=_NOT_FOUND,
)
async def get_session(session_id: str, service: Service, owner: Owner) -> dict[str, Any]:
    return service.get(owner, session_id).to_dict()


@router.delete(
    "/terminal/sessions/{session_id}",
    status_code=204,
    response_class=Response,
    summary="Close a terminal",
    responses=_NOT_FOUND,
)
async def close_session(session_id: str, service: Service, owner: Owner) -> Response:
    service.close(owner, session_id)
    return Response(status_code=204)


@router.post(
    "/terminal/sessions/{session_id}/exec",
    response_model=TurnOut,
    summary="Type one command line",
    responses={
        **_NOT_FOUND,
        409: {"description": "A command is still running in this session."},
        422: {"description": "The line is too long, or contains a NUL character."},
    },
    dependencies=[rate_limited("terminal")],
    openapi_extra=RUNS_CODE,
)
async def execute(session_id: str, body: ExecIn, service: Service, owner: Owner) -> dict[str, Any]:
    """Runs the line and answers with its output, exit code and the prompt to show next.
    Pipes, `&&`, `||`, `;`, quotes, `$VAR` and `>` / `>>` work; `exit` closes the session
    (`ended` is then true). A failing command is a 200 with a non-zero `exit_code`."""
    return (await service.execute(owner, session_id, body.line)).to_dict()


@router.get(
    "/terminal/sessions/{session_id}/history",
    response_model=list[HistoryEntryOut],
    summary="The command lines typed so far, oldest first",
    responses=_NOT_FOUND,
)
async def session_history(
    session_id: str,
    service: Service,
    owner: Owner,
    limit: Annotated[int | None, Query(ge=1, description="Only the most recent ones.")] = None,
) -> list[dict[str, Any]]:
    return [entry.to_dict() for entry in service.history(owner, session_id, limit)]


@router.get(
    "/terminal/commands", response_model=list[CommandOut], summary="The commands you can type"
)
async def list_commands(service: Service) -> list[dict[str, Any]]:
    return [command.to_dict() for command in service.commands()]


@router.get(
    "/terminal/status", response_model=TerminalStatusOut, summary="What the terminal can do here"
)
async def terminal_status(service: Service) -> dict[str, Any]:
    """Sessions open, the limit, how many commands and simulated packages there are, and
    whether `nix eval` can reach the runner."""
    return service.status().to_dict()
