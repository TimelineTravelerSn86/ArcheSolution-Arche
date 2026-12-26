"""The notebook routes' own logic, run against stand-ins for FastAPI and pydantic.

It calls each route function directly with a real engine behind it, so everything the routes do
(build inputs, call the service, shape answers, choose status codes, set headers) is checked
here. That FastAPI itself accepts these routes, validates bodies and renders the answers is
checked by tests/test_nixstudio/test_app_fastapi_notebooks.py, which needs the real libraries.
"""

import asyncio
import inspect

import pytest
from fastapi_stubs import stubbed

from arche.engine.presets import standard
from arche.ext.database import DatabaseApi
from arche.settings import EnvSource, SettingsApi
from nixstudio.notebooks import (
    CellNotFoundError,
    NotebookNotFoundError,
    NotebooksApi,
    NotebooksProtocol,
    RevisionConflictError,
)
from nixstudio.runner import CellKind, RunnerApi, RunnerDisabledError


def served(body):
    """Run ``body(api, service, call)`` with the routes imported against stand-ins."""

    def test():
        with stubbed() as api:
            environ = {
                "ARCHE_LOG_CONSOLE": "false",
                "ARCHE_DB_PATH": ":memory:",
                "ARCHE_RUNNER_MODE": "simulated",
            }
            engine = standard(settings=SettingsApi(sources=[EnvSource(environ=environ)]))
            engine.use(DatabaseApi()).use(RunnerApi()).use(NotebooksApi())

            async def main():
                async with engine:
                    service = engine.get(NotebooksProtocol)

                    async def call(method, path, **arguments):
                        function, _ = api.routes.router.routes[(method, path)]
                        wanted = inspect.signature(function).parameters  # /formats has no owner
                        given = {"service": service, "owner": "demo", "bash": True, **arguments}
                        return await function(**{k: v for k, v in given.items() if k in wanted})

                    return await body(api, service, call)

            return asyncio.run(main())

    test.__name__, test.__doc__ = body.__name__, body.__doc__
    return test


# -- the route table ----------------------------------------------------------------------
@served
async def test_the_route_table_is_exactly_this(api, service, call):
    table = {
        key: options.get("status_code", 200)
        for key, (_, options) in api.routes.router.routes.items()
    }
    assert table == {
        ("GET", "/notebooks"): 200,
        ("POST", "/notebooks"): 201,
        ("POST", "/notebooks/import"): 201,
        ("POST", "/notebooks/import/raw"): 201,
        ("GET", "/notebooks/{notebook_id}"): 200,
        ("PATCH", "/notebooks/{notebook_id}"): 200,
        ("DELETE", "/notebooks/{notebook_id}"): 204,
        ("POST", "/notebooks/{notebook_id}/duplicate"): 201,
        ("GET", "/notebooks/{notebook_id}/export"): 200,
        ("DELETE", "/notebooks/{notebook_id}/outputs"): 200,
        ("POST", "/notebooks/{notebook_id}/cells"): 201,
        ("PATCH", "/notebooks/{notebook_id}/cells/{cell_id}"): 200,
        ("DELETE", "/notebooks/{notebook_id}/cells/{cell_id}"): 200,
        ("POST", "/notebooks/{notebook_id}/cells/{cell_id}/move"): 200,
        ("POST", "/notebooks/{notebook_id}/cells/{cell_id}/run"): 200,
        ("POST", "/notebooks/{notebook_id}/cells/{cell_id}/run/stream"): 200,
        ("POST", "/notebooks/{notebook_id}/run/stream"): 200,
        ("DELETE", "/notebooks/{notebook_id}/cells/{cell_id}/outputs"): 200,
        ("GET", "/tags"): 200,
        ("GET", "/search"): 200,
        ("GET", "/formats"): 200,
    }


@served
async def test_every_route_documents_itself(api, service, call):
    for (method, path), (function, options) in api.routes.router.routes.items():
        assert options.get("summary"), f"{method} {path} has no summary"


@served
async def test_the_literal_import_paths_are_declared_before_the_one_with_a_variable(
    api, service, call
):
    paths = [path for _, path in api.routes.router.routes]
    assert paths.index("/notebooks/import") < paths.index("/notebooks/{notebook_id}")
    assert paths.index("/notebooks/import/raw") < paths.index("/notebooks/{notebook_id}")


# -- notebooks ----------------------------------------------------------------------------
@served
async def test_create_read_rename_and_delete(api, service, call):
    body = api.schemas.NotebookCreateIn(
        title="First", tags=["Nix"], cells=[api.schemas.CellIn(kind="nix", source="1 + 1")]
    )
    created = await call("POST", "/notebooks", body=body)
    assert (created["title"], created["tags"], created["revision"]) == ("First", ["nix"], 1)
    assert created["cells"][0]["source"] == "1 + 1" and "owner" not in created
    nid = created["id"]
    assert (await call("GET", "/notebooks/{notebook_id}", notebook_id=nid))["id"] == nid
    patch = api.schemas.NotebookPatchIn(title="Renamed", revision=1)
    summary = await call("PATCH", "/notebooks/{notebook_id}", notebook_id=nid, body=patch)
    assert (summary["title"], summary["revision"], summary["cell_count"]) == ("Renamed", 2, 1)
    stale = api.schemas.NotebookPatchIn(title="Late", revision=1)
    with pytest.raises(RevisionConflictError):  # the app's handler turns this into 409
        await call("PATCH", "/notebooks/{notebook_id}", notebook_id=nid, body=stale)
    gone = await call("DELETE", "/notebooks/{notebook_id}", notebook_id=nid)
    assert gone.status_code == 204 and not gone.content


@served
async def test_listing_passes_its_arguments_through(api, service, call):
    for index in range(3):
        await service.create("demo", title=f"nb {index}", tags=["x"] if index else [])
    page = await call("GET", "/notebooks", tag="x", q=None, order="title", limit=1, offset=1)
    assert (page["total"], page["limit"], page["offset"], len(page["items"])) == (2, 1, 1, 1)
    assert page["items"][0]["title"] == "nb 2"


@served
async def test_duplicate_with_and_without_a_body(api, service, call):
    nid = (await service.create("demo", title="Orig")).id
    plain = await call("POST", "/notebooks/{notebook_id}/duplicate", notebook_id=nid)
    named = await call(
        "POST",
        "/notebooks/{notebook_id}/duplicate",
        notebook_id=nid,
        body=api.schemas.DuplicateIn(title="Mine"),
    )
    assert (plain["title"], named["title"]) == ("Orig (copy)", "Mine")
    assert len({nid, plain["id"], named["id"]}) == 3


@served
async def test_export_is_a_download_with_the_right_type_and_name(api, service, call):
    nid = (await service.create("demo", title="My notes")).id
    response = await call("GET", "/notebooks/{notebook_id}/export", notebook_id=nid, format="nix")
    assert response.media_type == "text/x-nix" and response.content.startswith("# title: My notes")
    assert response.headers["Content-Disposition"] == (
        "attachment; filename=\"My-notes.nix\"; filename*=UTF-8''My-notes.nix"
    )
    default = await call("GET", "/notebooks/{notebook_id}/export", notebook_id=nid, format="ipynb")
    assert default.media_type == "application/x-ipynb+json"


# -- import -------------------------------------------------------------------------------
@served
async def test_import_from_a_json_body_returns_the_notebook_and_warnings(api, service, call):
    body = api.schemas.ImportIn(
        content="# %% nix\n1 + 1\n", format=None, filename="x.nix", title=None
    )
    result = await call("POST", "/notebooks/import", body=body)
    assert result["warnings"] == [] and result["notebook"]["title"] == "x"
    assert result["notebook"]["cells"][0]["source"] == "1 + 1"


@served
async def test_import_raw_reads_the_body_and_the_query_arguments(api, service, call):
    request = api.routes.Request(body=b"# %% nix\n2\n", headers={"content-length": "11"})
    result = await call(
        "POST",
        "/notebooks/import/raw",
        request=request,
        filename="raw.nix",
        format=None,
        title="Titled",
    )
    assert (
        result["notebook"]["title"] == "Titled" and result["notebook"]["cells"][0]["source"] == "2"
    )


@served
async def test_import_raw_strips_a_byte_order_mark_and_joins_chunks(api, service, call):
    request = api.routes.Request(chunks=[b"\xef\xbb\xbf# %% nix\n", b"1 + ", b"1\n"])
    result = await call(
        "POST", "/notebooks/import/raw", request=request, filename=None, format="nix", title=None
    )
    assert result["notebook"]["cells"][0]["source"] == "1 + 1"


@served
async def test_import_raw_refuses_a_big_upload_by_its_declared_size_before_reading(
    api, service, call
):
    limit = service.max_import_bytes
    request = api.routes.Request(chunks=[], headers={"content-length": str(limit + 1)})
    with pytest.raises(api.routes.HTTPException) as caught:
        await call(
            "POST", "/notebooks/import/raw", request=request, filename=None, format=None, title=None
        )
    assert caught.value.status_code == 413


@served
async def test_import_raw_refuses_a_big_upload_that_lies_about_its_size(api, service, call):
    limit = service.max_import_bytes
    request = api.routes.Request(chunks=[b"x" * limit, b"x"], headers={})
    with pytest.raises(api.routes.HTTPException) as caught:
        await call(
            "POST", "/notebooks/import/raw", request=request, filename=None, format=None, title=None
        )
    assert caught.value.status_code == 413


@served
async def test_import_raw_refuses_bytes_that_are_not_utf8(api, service, call):
    request = api.routes.Request(body=b"\xff\xfe\x00bad")
    with pytest.raises(api.routes.HTTPException) as caught:
        await call(
            "POST", "/notebooks/import/raw", request=request, filename=None, format=None, title=None
        )
    assert caught.value.status_code == 422 and "UTF-8" in caught.value.detail


# -- cells --------------------------------------------------------------------------------
@served
async def test_a_cell_can_be_added_edited_moved_run_and_deleted(api, service, call):
    nid = (await service.create("demo", cells=[])).id
    path = "/notebooks/{notebook_id}/cells"
    add = api.schemas.CellAddIn(kind="nix", source="let x = 2; in x * 21", index=None, revision=1)
    added = await call("POST", path, notebook_id=nid, body=add)
    cid = added["cell"]["id"]
    assert added["revision"] == 2 and added["cell"]["source"] == "let x = 2; in x * 21"
    await call(
        "POST",
        path,
        notebook_id=nid,
        body=api.schemas.CellAddIn(kind="markdown", source="# note", index=0),
    )
    edit = api.schemas.CellPatchIn(source="1 + 1", revision=3)
    edited = await call("PATCH", path + "/{cell_id}", notebook_id=nid, cell_id=cid, body=edit)
    assert edited["cell"]["source"] == "1 + 1" and edited["revision"] == 4
    moved = await call(
        "POST",
        path + "/{cell_id}/move",
        notebook_id=nid,
        cell_id=cid,
        body=api.schemas.CellMoveIn(index=0, revision=None),
    )
    assert moved["revision"] == 5
    ran = await call("POST", path + "/{cell_id}/run", notebook_id=nid, cell_id=cid, body=None)
    assert (
        ran["stored"]
        and ran["execution"]["stdout"] == "2\n"
        and ran["cell"]["execution_count"] == 1
    )
    cleared = await call("DELETE", path + "/{cell_id}/outputs", notebook_id=nid, cell_id=cid)
    assert cleared == {"cleared": 1}
    deleted = await call("DELETE", path + "/{cell_id}", notebook_id=nid, cell_id=cid, revision=5)
    assert deleted["cell"] is None and deleted["revision"] == 6
    with pytest.raises(CellNotFoundError):
        await call("DELETE", path + "/{cell_id}", notebook_id=nid, cell_id=cid, revision=None)


@served
async def test_running_passes_the_timeout_from_the_body(api, service, call):
    seen = []

    class Spy:
        async def run(self, request):
            seen.append(request.timeout)
            return await RunnerStub.run(request)

    from nixstudio.runner import Execution

    class RunnerStub:
        @staticmethod
        async def run(request):
            return Execution("spy", "cmd", "ok\n", "", 0, 1.0)

    service.use_runner(Spy())
    notebook = await service.create("demo", cells=[api.schemas.CellIn(source="1").to_draft()])
    path = "/notebooks/{notebook_id}/cells/{cell_id}/run"
    cid = notebook.cells[0].id
    await call(
        "POST", path, notebook_id=notebook.id, cell_id=cid, body=api.schemas.CellRunIn(timeout=2.5)
    )
    await call("POST", path, notebook_id=notebook.id, cell_id=cid, body=None)
    assert seen == [2.5, None]


@served
async def test_clearing_every_output_of_a_notebook(api, service, call):
    notebook = await service.create(
        "demo", cells=[api.schemas.CellIn(source="1 + 1").to_draft()] * 2
    )
    for cell in notebook.cells:
        await service.run_cell("demo", notebook.id, cell.id)
    assert await call("DELETE", "/notebooks/{notebook_id}/outputs", notebook_id=notebook.id) == {
        "cleared": 2
    }


# -- tags, search, formats ----------------------------------------------------------------
@served
async def test_tags_search_and_formats_are_plain_lists(api, service, call):
    draft = api.schemas.CellIn(kind="bash", source="nix flake check").to_draft()
    await service.create("demo", title="Flake notes", tags=["nix"], cells=[draft])
    assert await call("GET", "/tags") == [{"tag": "nix", "count": 1}]
    hits = await call("GET", "/search", q="flake", tag=None, kind=None, limit=None)
    assert [(h["match"], h["kind"]) for h in hits] == [("title", None), ("cell", "bash")]
    assert hits[1]["snippet"] == "nix flake check" and hits[1]["line"] == 1
    formats = await call("GET", "/formats")
    assert [f["name"] for f in formats] == ["ipynb", "json", "nix"]
    assert set(formats[0]) == {"name", "extension", "media_type", "description"}


# -- the schemas --------------------------------------------------------------------------
@served
async def test_request_bodies_turn_into_domain_inputs(api, service, call):
    draft = api.schemas.CellIn(
        kind="bash", source="ls", json_output=True, metadata={"a": 1}
    ).to_draft()
    assert (str(draft.kind), draft.source, draft.json_output, draft.metadata) == (
        "bash",
        "ls",
        True,
        {"a": 1},
    )
    patch = api.schemas.CellPatchIn(source="x").to_patch()
    assert (patch.source, patch.kind, patch.mode, patch.json_output, patch.metadata) == (
        "x",
        None,
        None,
        None,
        None,
    )
    assert api.schemas.NotebookCreateIn().tags == [] and api.schemas.NotebookCreateIn().cells == []


@served
async def test_the_defaults_of_a_new_cell_are_a_nix_cell_in_eval_mode(api, service, call):
    cell = api.schemas.CellIn()
    assert (str(cell.kind), cell.source, str(cell.mode), cell.json_output) == (
        "nix",
        "",
        "eval",
        False,
    )


# -- error handling -----------------------------------------------------------------------
@served
async def test_the_handler_answers_with_status_detail_and_headers(api, service, call):
    answer = await api.handlers.domain_error_handler(None, RevisionConflictError(1, 5))
    assert answer.status_code == 409 and answer.content == {
        "detail": str(RevisionConflictError(1, 5))
    }
    assert answer.headers == {"X-Current-Revision": "5"}
    missing = await api.handlers.domain_error_handler(None, CellNotFoundError("no cell 'x'"))
    assert (missing.status_code, missing.content) == (404, {"detail": "no cell 'x'"})


@served
async def test_the_app_registers_a_handler_for_every_family_and_every_router(api, service, call):
    from arche.ext.database import DatabaseError
    from nixstudio.auth import AuthError
    from nixstudio.catalog import CatalogError
    from nixstudio.closure import ClosureError
    from nixstudio.diff import DiffError
    from nixstudio.nix import NixError
    from nixstudio.notebooks import NotebooksError
    from nixstudio.runner import RunnerError
    from nixstudio.scope import ScopeError
    from nixstudio.terminal import TerminalError

    app = api.app.create_app(standard(settings=SettingsApi(sources=[EnvSource(environ={})])))
    assert set(app.handlers) == {
        RunnerError,
        NotebooksError,
        DatabaseError,
        NixError,
        ClosureError,
        DiffError,
        CatalogError,
        TerminalError,
        AuthError,
        ScopeError,
    }
    # sign-in, runner, notebooks, closures, diff, catalog and terminal all live under /api
    assert [prefix for _, prefix in app.routers][-7:] == ["/api"] * 7


@served
async def test_the_default_engine_is_made_of_these_extensions(api, service, call):
    engine = api.app.build_engine(SettingsApi(sources=[EnvSource(environ={})]))
    assert engine.wire().order == (
        "arche.settings",
        "arche.logging",
        "arche.pool",
        "arche.ext.database",
        "arche.telemetry",
        "arche.limits",
        "nixstudio.scope",
        "nixstudio.nix",
        "nixstudio.closure",
        "nixstudio.diff",
        "nixstudio.workspace",
        "nixstudio.runner",
        "nixstudio.notebooks",
        "nixstudio.catalog",
        "nixstudio.terminal",
        "nixstudio.auth",
    )


# -- streaming ----------------------------------------------------------------------------
async def read_frames(response):
    """What a client would receive: the response body, frame by frame."""
    return [frame async for frame in response.content]


def event_names(frames):
    return [f.splitlines()[1].removeprefix("event: ") for f in frames if not f.startswith(":")]


@served
async def test_a_cell_run_streams_as_server_sent_events(api, service, call):
    notebook = await service.create(
        "demo", cells=[api.schemas.CellIn(source="let x = 2; in x * 21").to_draft()]
    )
    path = "/notebooks/{notebook_id}/cells/{cell_id}/run/stream"
    response = await call(
        "POST", path, notebook_id=notebook.id, cell_id=notebook.cells[0].id, body=None
    )
    assert response.media_type == "text/event-stream" and response.status_code == 200
    assert response.headers == {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    frames = await read_frames(response)
    assert event_names(frames) == ["started", "output", "finished"]
    assert '"text":"42\\n"' in frames[1] and '"stored":true' in frames[2]
    assert (await service.get("demo", notebook.id)).cells[0].outputs[0].text == "42\n"


@served
async def test_a_stream_passes_the_timeout_and_refuses_before_opening(api, service, call):
    from nixstudio.notebooks import InvalidNotebookError

    notebook = await service.create(
        "demo",
        cells=[
            api.schemas.CellIn(kind="markdown", source="# hi").to_draft(),
            api.schemas.CellIn(source="1 + 1").to_draft(),
        ],
    )
    text, code = notebook.cells
    path = "/notebooks/{notebook_id}/cells/{cell_id}/run/stream"
    with pytest.raises(InvalidNotebookError):  # raised by the handler: the app answers 422
        await call("POST", path, notebook_id=notebook.id, cell_id=text.id, body=None)
    with pytest.raises(CellNotFoundError):
        await call("POST", path, notebook_id=notebook.id, cell_id="ghost", body=None)
    seen = []
    real = service._runner

    class Spy:
        def stream(self, request):
            seen.append(request.timeout)
            return real.stream(request)

    service.use_runner(Spy())
    response = await call(
        "POST",
        path,
        notebook_id=notebook.id,
        cell_id=code.id,
        body=api.schemas.CellRunIn(timeout=1.5),
    )
    await read_frames(response)
    assert seen == [1.5]


@served
async def test_a_notebook_run_streams_every_cell_and_a_summary(api, service, call):
    notebook = await service.create(
        "demo",
        cells=[
            api.schemas.CellIn(source="1 + 1").to_draft(),
            api.schemas.CellIn(source="not nix").to_draft(),
            api.schemas.CellIn(source="2").to_draft(),
        ],
    )
    response = await call(
        "POST", "/notebooks/{notebook_id}/run/stream", notebook_id=notebook.id, body=None
    )
    frames = await read_frames(response)
    assert event_names(frames) == [
        "started",
        "output",
        "finished",
        "started",
        "output",
        "finished",
        "skipped",
        "done",
    ]
    assert '"ran":2,"failed":1,"skipped":1,"stopped":true' in frames[-1]


@served
async def test_a_notebook_run_takes_its_options_from_the_body(api, service, call):
    notebook = await service.create(
        "demo",
        cells=[
            api.schemas.CellIn(source="not nix").to_draft(),
            api.schemas.CellIn(source="1 + 1").to_draft(),
        ],
    )
    path = "/notebooks/{notebook_id}/run/stream"
    carry_on = api.schemas.RunAllIn(stop_on_error=False)
    frames = await read_frames(await call("POST", path, notebook_id=notebook.id, body=carry_on))
    assert (
        '"ran":2,"failed":1,"skipped":0,"stopped":false' in frames[-1]
    )  # it went past the failure
    only_second = api.schemas.RunAllIn(cells=[notebook.cells[1].id])
    frames = await read_frames(await call("POST", path, notebook_id=notebook.id, body=only_second))
    assert event_names(frames) == ["started", "output", "finished", "done"]
    assert '"ran":1,"failed":0' in frames[-1]
    defaults = api.schemas.RunAllIn()
    assert (defaults.cells, defaults.stop_on_error, defaults.timeout) == (None, True, None)


@served
async def test_a_notebook_run_refuses_an_unknown_notebook_before_opening(api, service, call):
    with pytest.raises(NotebookNotFoundError):
        await call("POST", "/notebooks/{notebook_id}/run/stream", notebook_id="nope", body=None)


@served
async def test_the_one_off_run_streams_too_and_maps_refusals_to_http_errors(api, service, call):
    runner = service._runner
    ok = await api.runner_routes.stream_run(api.schemas.RunIn(code="1 + 1"), runner, True)
    assert ok.media_type == "text/event-stream"
    assert event_names(await read_frames(ok)) == ["started", "output", "finished"]
    with pytest.raises(api.runner_routes.HTTPException) as empty:
        await api.runner_routes.stream_run(api.schemas.RunIn(code="   "), runner, True)
    assert empty.value.status_code == 422

    class Busy:
        def stream(self, request):
            from nixstudio.runner import RunnerBusyError

            raise RunnerBusyError("too many cells")

    with pytest.raises(api.runner_routes.HTTPException) as busy:
        await api.runner_routes.stream_run(api.schemas.RunIn(code="1"), Busy(), True)
    assert busy.value.status_code == 429 and busy.value.headers == {"Retry-After": "1"}


# -- a caller who may not run bash --------------------------------------------------------
async def with_a_bash_cell(api, service):
    return await service.create(
        "demo",
        cells=[
            api.schemas.CellIn(source="1 + 1").to_draft(),
            api.schemas.CellIn(kind="bash", source="echo hello").to_draft(),
            api.schemas.CellIn(source="1 + 1").to_draft(),
        ],
    )


@served
async def test_a_caller_who_may_not_run_bash_is_refused_before_anything_runs(api, service, call):
    notebook = await with_a_bash_cell(api, service)
    nix_cell, bash_cell, _ = notebook.cells
    path = "/notebooks/{notebook_id}/cells/{cell_id}/run"
    with pytest.raises(RunnerDisabledError, match="signed-in accounts"):
        await call(
            "POST", path, notebook_id=notebook.id, cell_id=bash_cell.id, bash=False, body=None
        )
    with pytest.raises(RunnerDisabledError):
        await call(
            "POST",
            path + "/stream",
            notebook_id=notebook.id,
            cell_id=bash_cell.id,
            bash=False,
            body=None,
        )
    ran = await call(
        "POST", path, notebook_id=notebook.id, cell_id=nix_cell.id, bash=False, body=None
    )
    assert ran["execution"]["stdout"] == "2\n"  # their Nix cells are as before
    after = await service.get("demo", notebook.id)
    assert not after.cells[1].outputs and after.cells[1].execution_count is None


@served
async def test_running_a_whole_notebook_skips_bash_cells_for_such_a_caller_without_failing(
    api, service, call
):
    notebook = await with_a_bash_cell(api, service)
    response = await call(
        "POST",
        "/notebooks/{notebook_id}/run/stream",
        notebook_id=notebook.id,
        bash=False,
        body=None,
    )
    frames = await read_frames(response)
    names = event_names(frames)
    assert names.count("finished") == 2 and names.count("skipped") == 1
    assert "bash cells are for signed-in accounts" in "".join(frames)
    done = frames[-1]
    assert done.endswith('data: {"ran":2,"failed":0,"skipped":1,"stopped":false}\n\n')


@served
async def test_everyone_else_runs_bash_as_before(api, service, call):
    notebook = await with_a_bash_cell(api, service)
    _, bash_cell, _ = notebook.cells
    path = "/notebooks/{notebook_id}/cells/{cell_id}/run"
    ran = await call("POST", path, notebook_id=notebook.id, cell_id=bash_cell.id, body=None)
    assert ran["execution"] is not None  # the simulated runner answers; nothing refused it


@served
async def test_the_one_off_run_routes_refuse_bash_for_such_a_caller_with_a_403(api, service, call):
    runner = service._runner
    for route in (api.runner_routes.run_cell, api.runner_routes.stream_run):
        with pytest.raises(api.runner_routes.HTTPException) as refused:
            await route(api.schemas.RunIn(code="echo hi", kind=CellKind.BASH), runner, False)
        assert refused.value.status_code == 403
    nix = await api.runner_routes.run_cell(api.schemas.RunIn(code="1 + 1"), runner, False)
    assert nix["stdout"] == "2\n"
