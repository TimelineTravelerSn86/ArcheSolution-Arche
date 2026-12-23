"""The notebooks' HTTP routes. Thin on purpose: validate, call the service, shape the answer.

Errors are not caught here: ``api.handlers`` turns every domain error into its HTTP answer.
Optimistic concurrency: send the ``revision`` you last read in the body (or, for DELETE, as a
query parameter) and a stale edit is refused with 409 and an ``X-Current-Revision`` header.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse

from arche.hosts.fastapi import Provide
from nixstudio.api.deps import RUNS_CODE, CanRunBash, Owner
from nixstudio.api.limits import RUN_ALL_COST, rate_limited
from nixstudio.api.openapi import Responses
from nixstudio.api.schemas import (
    CellAddIn,
    CellMoveIn,
    CellPatchIn,
    CellRunIn,
    CellRunOut,
    ChangeOut,
    ClearedOut,
    DuplicateIn,
    FormatOut,
    ImportIn,
    ImportOut,
    NotebookCreateIn,
    NotebookOut,
    NotebookPatchIn,
    NotebookSummaryOut,
    PageOut,
    RunAllIn,
    SearchHitOut,
    TagOut,
)
from nixstudio.api.sse import primed
from nixstudio.api.streaming import EVENT_STREAM_RESPONSE, event_stream
from nixstudio.api.support import (
    change_dict,
    content_disposition,
    import_dict,
    page_dict,
    run_dict,
)
from nixstudio.notebooks import LIST_ORDERS, NotebooksProtocol

router = APIRouter(tags=["notebooks"])

Service = Annotated[NotebooksProtocol, Provide(NotebooksProtocol)]
_NOT_FOUND: Responses = {404: {"description": "No such notebook or cell."}}
_CONFLICT: Responses = {409: {"description": "The notebook changed since `revision` was read."}}


# -- notebooks ----------------------------------------------------------------------------
@router.get("/notebooks", response_model=PageOut, summary="List notebooks")
async def list_notebooks(
    service: Service,
    owner: Owner,
    tag: str | None = None,
    q: Annotated[str | None, Query(description="Words that must appear in the title.")] = None,
    order: Annotated[str, Query(description=f"One of: {', '.join(LIST_ORDERS)}.")] = "updated",
    limit: Annotated[int | None, Query(ge=1)] = None,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    page = await service.list(owner, tag=tag, query=q, order=order, limit=limit, offset=offset)
    return page_dict(page)


@router.post("/notebooks", response_model=NotebookOut, status_code=201, summary="Create a notebook")
async def create_notebook(body: NotebookCreateIn, service: Service, owner: Owner) -> dict[str, Any]:
    notebook = await service.create(
        owner, title=body.title, tags=body.tags, cells=[c.to_draft() for c in body.cells]
    )
    return notebook.to_dict()


@router.post(
    "/notebooks/import",
    response_model=ImportOut,
    status_code=201,
    summary="Import a notebook from a JSON body",
    responses={413: {"description": "The file is larger than the import limit."}},
)
async def import_notebook(body: ImportIn, service: Service, owner: Owner) -> dict[str, Any]:
    """Send the file's text as ``content``. Formats: ``ipynb``, ``json`` (Nix Studio) and ``nix``
    (plain text with ``# %%`` markers, or any single Nix file). Leave ``format`` out to detect."""
    notebook, warnings = await service.import_notebook(
        owner, body.content, format=body.format, filename=body.filename, title=body.title
    )
    return import_dict(notebook, warnings)


@router.post(
    "/notebooks/import/raw",
    response_model=ImportOut,
    status_code=201,
    summary="Import a notebook sent as the raw request body",
    responses={413: {"description": "The file is larger than the import limit."}},
)
async def import_raw(
    request: Request,
    service: Service,
    owner: Owner,
    filename: str | None = None,
    format: str | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    """For ``curl --data-binary @notebook.ipynb '.../import/raw?filename=notebook.ipynb'``."""
    limit = service.max_import_bytes
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limit:
        raise HTTPException(413, f"the file is larger than the {limit} byte limit")
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise HTTPException(413, f"the file is larger than the {limit} byte limit")
        chunks.append(chunk)
    try:
        text = b"".join(chunks).decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(422, "the file is not UTF-8 text") from None
    notebook, warnings = await service.import_notebook(
        owner, text, format=format, filename=filename, title=title
    )
    return import_dict(notebook, warnings)


@router.get(
    "/notebooks/{notebook_id}",
    response_model=NotebookOut,
    summary="Read a notebook with all its cells",
    responses=_NOT_FOUND,
)
async def get_notebook(notebook_id: str, service: Service, owner: Owner) -> dict[str, Any]:
    return (await service.get(owner, notebook_id)).to_dict()


@router.patch(
    "/notebooks/{notebook_id}",
    response_model=NotebookSummaryOut,
    summary="Rename, retag or change the metadata of a notebook",
    responses={**_NOT_FOUND, **_CONFLICT},
)
async def patch_notebook(
    notebook_id: str, body: NotebookPatchIn, service: Service, owner: Owner
) -> dict[str, Any]:
    summary = await service.update(
        owner,
        notebook_id,
        title=body.title,
        tags=body.tags,
        metadata=body.metadata,
        expected_revision=body.revision,
    )
    return summary.to_dict()


@router.delete(
    "/notebooks/{notebook_id}",
    status_code=204,
    response_class=Response,
    summary="Delete a notebook",
    responses=_NOT_FOUND,
)
async def delete_notebook(notebook_id: str, service: Service, owner: Owner) -> Response:
    await service.delete(owner, notebook_id)
    return Response(status_code=204)


@router.post(
    "/notebooks/{notebook_id}/duplicate",
    response_model=NotebookOut,
    status_code=201,
    summary="Copy a notebook, outputs included",
    responses=_NOT_FOUND,
)
async def duplicate_notebook(
    notebook_id: str, service: Service, owner: Owner, body: DuplicateIn | None = None
) -> dict[str, Any]:
    title = body.title if body else None
    return (await service.duplicate(owner, notebook_id, title=title)).to_dict()


@router.get(
    "/notebooks/{notebook_id}/export",
    summary="Download a notebook as a file",
    response_class=Response,
    responses=_NOT_FOUND,
)
async def export_notebook(
    notebook_id: str,
    service: Service,
    owner: Owner,
    format: Annotated[str, Query(description="ipynb, json or nix (see /formats).")] = "ipynb",
) -> Response:
    exported = await service.export(owner, notebook_id, format)
    return Response(
        exported.content,
        media_type=exported.media_type,
        headers={"Content-Disposition": content_disposition(exported.filename)},
    )


@router.delete(
    "/notebooks/{notebook_id}/outputs",
    response_model=ClearedOut,
    summary="Clear every cell's saved output",
    responses=_NOT_FOUND,
)
async def clear_notebook_outputs(
    notebook_id: str, service: Service, owner: Owner
) -> dict[str, Any]:
    return {"cleared": await service.clear_outputs(owner, notebook_id)}


# -- cells --------------------------------------------------------------------------------
@router.post(
    "/notebooks/{notebook_id}/cells",
    response_model=ChangeOut,
    status_code=201,
    summary="Add a cell",
    responses={**_NOT_FOUND, **_CONFLICT},
)
async def add_cell(
    notebook_id: str, body: CellAddIn, service: Service, owner: Owner
) -> dict[str, Any]:
    change = await service.add_cell(
        owner, notebook_id, body.to_draft(), index=body.index, expected_revision=body.revision
    )
    return change_dict(change)


@router.patch(
    "/notebooks/{notebook_id}/cells/{cell_id}",
    response_model=ChangeOut,
    summary="Edit a cell",
    responses={**_NOT_FOUND, **_CONFLICT},
)
async def patch_cell(
    notebook_id: str, cell_id: str, body: CellPatchIn, service: Service, owner: Owner
) -> dict[str, Any]:
    change = await service.update_cell(
        owner, notebook_id, cell_id, body.to_patch(), expected_revision=body.revision
    )
    return change_dict(change)


@router.delete(
    "/notebooks/{notebook_id}/cells/{cell_id}",
    response_model=ChangeOut,
    summary="Delete a cell",
    responses={**_NOT_FOUND, **_CONFLICT},
)
async def delete_cell(
    notebook_id: str,
    cell_id: str,
    service: Service,
    owner: Owner,
    revision: Annotated[int | None, Query(ge=1)] = None,
) -> dict[str, Any]:
    change = await service.delete_cell(owner, notebook_id, cell_id, expected_revision=revision)
    return change_dict(change)


@router.post(
    "/notebooks/{notebook_id}/cells/{cell_id}/move",
    response_model=ChangeOut,
    summary="Move a cell to a new position",
    responses={**_NOT_FOUND, **_CONFLICT},
)
async def move_cell(
    notebook_id: str, cell_id: str, body: CellMoveIn, service: Service, owner: Owner
) -> dict[str, Any]:
    change = await service.move_cell(
        owner, notebook_id, cell_id, body.index, expected_revision=body.revision
    )
    return change_dict(change)


@router.post(
    "/notebooks/{notebook_id}/cells/{cell_id}/run",
    response_model=CellRunOut,
    summary="Run a stored cell and save its output",
    responses={
        **_NOT_FOUND,
        403: {"description": "This kind of cell is disabled on this server."},
        429: {"description": "Too many cells are running; retry shortly."},
        503: {"description": "Cells cannot be run right now."},
    },
    dependencies=[rate_limited("run")],
    openapi_extra=RUNS_CODE,
)
async def run_cell(
    notebook_id: str,
    cell_id: str,
    service: Service,
    owner: Owner,
    bash: CanRunBash,
    body: CellRunIn | None = None,
) -> dict[str, Any]:
    """The output replaces the cell's previous one and gets the next execution count. Saving
    it does not change the notebook's revision. If the cell was edited while it ran, the
    result is returned with ``stored: false`` and nothing is saved."""
    run = await service.run_cell(
        owner, notebook_id, cell_id, timeout=body.timeout if body else None, bash=bash
    )
    return run_dict(run)


@router.post(
    "/notebooks/{notebook_id}/cells/{cell_id}/run/stream",
    response_class=StreamingResponse,
    summary="Run a stored cell and watch its output arrive",
    responses={**_NOT_FOUND, **EVENT_STREAM_RESPONSE},
    dependencies=[rate_limited("run")],
    openapi_extra=RUNS_CODE,
)
async def stream_cell(
    notebook_id: str,
    cell_id: str,
    service: Service,
    owner: Owner,
    bash: CanRunBash,
    body: CellRunIn | None = None,
) -> StreamingResponse:
    """The same as ``run``, as server-sent events: ``started``, then ``output`` for each chunk
    of stdout or stderr as the cell prints it, then ``finished`` with the saved cell. Refusals
    (404, 422, 429...) are ordinary HTTP errors, sent before the stream opens. Closing the
    connection cancels the run, kills what it started, and saves nothing."""
    timeout = body.timeout if body else None
    events = service.stream_cell(owner, notebook_id, cell_id, timeout=timeout, bash=bash)
    return event_stream(await primed(events))


@router.post(
    "/notebooks/{notebook_id}/run/stream",
    response_class=StreamingResponse,
    summary="Run a notebook's code cells in order and watch them",
    responses={**_NOT_FOUND, **EVENT_STREAM_RESPONSE},
    dependencies=[rate_limited("run", cost=RUN_ALL_COST)],
    openapi_extra=RUNS_CODE,
)
async def stream_notebook(
    notebook_id: str,
    service: Service,
    owner: Owner,
    bash: CanRunBash,
    body: RunAllIn | None = None,
) -> StreamingResponse:
    """Runs each code cell as ``run/stream`` does, in notebook order. A cell that was not run
    gets a ``skipped`` event; a final ``done`` event carries the totals. It costs as much of
    the caller's allowance as five single runs, whatever the notebook holds."""
    options = body or RunAllIn()
    events = service.stream_notebook(
        owner,
        notebook_id,
        cells=options.cells,
        stop_on_error=options.stop_on_error,
        timeout=options.timeout,
        bash=bash,
    )
    return event_stream(await primed(events))


@router.delete(
    "/notebooks/{notebook_id}/cells/{cell_id}/outputs",
    response_model=ClearedOut,
    summary="Clear one cell's saved output",
    responses=_NOT_FOUND,
)
async def clear_cell_outputs(
    notebook_id: str, cell_id: str, service: Service, owner: Owner
) -> dict[str, Any]:
    return {"cleared": await service.clear_outputs(owner, notebook_id, cell_id)}


# -- tags, search, formats ----------------------------------------------------------------
@router.get("/tags", response_model=list[TagOut], summary="Every tag, with how many notebooks")
async def list_tags(service: Service, owner: Owner) -> list[dict[str, Any]]:
    return [{"tag": t.tag, "count": t.count} for t in await service.tags(owner)]


@router.get(
    "/search",
    response_model=list[SearchHitOut],
    summary="Search titles, tags and cell text across all notebooks",
    responses={422: {"description": "Neither a query nor a tag was given."}},
)
async def search(
    service: Service,
    owner: Owner,
    q: Annotated[str, Query(description="Every word must match (ASCII is case-insensitive).")] = "",
    tag: str | None = None,
    kind: Annotated[str | None, Query(description="Only cells of this kind.")] = None,
    limit: Annotated[int | None, Query(ge=1)] = None,
) -> list[dict[str, Any]]:
    hits = await service.search(owner, q, tag=tag, kind=kind, limit=limit)
    return [hit.to_dict() for hit in hits]


@router.get("/formats", response_model=list[FormatOut], summary="Import and export formats")
async def list_formats(service: Service) -> list[dict[str, Any]]:
    return [
        {
            "name": f.name,
            "extension": f.extension,
            "media_type": f.media_type,
            "description": f.description,
        }
        for f in service.formats()
    ]
