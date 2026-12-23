"""The runner's HTTP routes. Thin on purpose: validate, call the service, map errors."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

from arche.hosts.fastapi import Provide
from nixstudio.api.deps import RUNS_CODE, CanRunBash
from nixstudio.api.errors import http_error_for
from nixstudio.api.limits import rate_limited
from nixstudio.api.schemas import ExecutionOut, RunIn, RunnerStatusOut
from nixstudio.api.sse import primed
from nixstudio.api.streaming import EVENT_STREAM_RESPONSE, event_stream
from nixstudio.runner import CellKind, RunnerDisabledError, RunnerError, RunnerProtocol

router = APIRouter(tags=["runner"])


def refuse_bash_for_demo(body: RunIn, allowed: bool) -> None:
    if body.kind is CellKind.BASH and not allowed:
        raise RunnerDisabledError("bash cells are for signed-in accounts, not demo accounts")


@router.post(
    "/run",
    response_model=ExecutionOut,
    summary="Run one notebook cell",
    responses={
        403: {"description": "This kind of cell is disabled on this server."},
        422: {"description": "The cell is empty or too large."},
        429: {"description": "Too many cells are running; retry shortly (see Retry-After)."},
        503: {"description": "Cells cannot be run right now."},
    },
    dependencies=[rate_limited("run")],
    openapi_extra=RUNS_CODE,
)
async def run_cell(
    body: RunIn, runner: Annotated[RunnerProtocol, Provide(RunnerProtocol)], bash: CanRunBash
) -> dict[str, Any]:
    """Run a Nix or bash cell and return its output, exit code and timing."""
    try:
        refuse_bash_for_demo(body, bash)
        execution = await runner.run(body.to_request())
    except RunnerError as error:
        status, detail, headers = http_error_for(error)
        raise HTTPException(status_code=status, detail=detail, headers=headers) from error
    return execution.to_dict()


@router.post(
    "/run/stream",
    response_class=StreamingResponse,
    summary="Run one cell and watch its output arrive",
    responses={
        403: {"description": "This kind of cell is disabled on this server."},
        422: {"description": "The cell is empty or too large."},
        429: {"description": "Too many cells are running; retry shortly (see Retry-After)."},
        503: {"description": "Cells cannot be run right now."},
        **EVENT_STREAM_RESPONSE,
    },
    dependencies=[rate_limited("run")],
    openapi_extra=RUNS_CODE,
)
async def stream_run(
    body: RunIn, runner: Annotated[RunnerProtocol, Provide(RunnerProtocol)], bash: CanRunBash
) -> StreamingResponse:
    """``/run`` as server-sent events (``started``, ``output``..., ``finished``). Closing the
    connection cancels the run. Refusals are ordinary HTTP errors, sent before the stream opens.
    """
    try:
        refuse_bash_for_demo(body, bash)
        events = await primed(runner.stream(body.to_request()))
    except RunnerError as error:
        status, detail, headers = http_error_for(error)
        raise HTTPException(status_code=status, detail=detail, headers=headers) from error
    return event_stream(events)


@router.get("/runner", response_model=RunnerStatusOut, summary="How cells are being run")
async def runner_status(
    runner: Annotated[RunnerProtocol, Provide(RunnerProtocol)],
) -> dict[str, Any]:
    """The configured mode, whether real Nix is available, and current load."""
    return runner.status().to_dict()
