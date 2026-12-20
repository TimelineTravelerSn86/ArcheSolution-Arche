"""The catalog and terminal routes' own logic, run against stand-ins for FastAPI and pydantic,
on the engine the app really builds (``build_engine``): that is what makes it a test of the
composition too. The real FastAPI is exercised by test_app_fastapi_catalog_terminal.py."""

import asyncio
import inspect
import json

import pytest
from fastapi_stubs import stubbed

from arche.settings import EnvSource, SettingsApi
from nixstudio.catalog import (
    ENTRIES,
    CatalogProtocol,
    EntryNotFoundError,
    InvalidCatalogRequestError,
)
from nixstudio.notebooks import NotebookNotFoundError, NotebooksProtocol, RevisionConflictError
from nixstudio.terminal import (
    InvalidCommandLineError,
    InvalidSessionRequestError,
    SessionNotFoundError,
    TerminalProtocol,
)

ENV = {"ARCHE_LOG_CONSOLE": "false", "ARCHE_DB_PATH": ":memory:", "ARCHE_RUNNER_MODE": "simulated"}
SESSIONS = "/terminal/sessions"
SESSION = "/terminal/sessions/{session_id}"
INJECT = "/catalog/{entry_id}/inject"


def served(body):
    """Run ``body(api, call, engine)`` with the routes imported against stand-ins."""

    def test():
        with stubbed() as api:
            engine = api.app.build_engine(SettingsApi(sources=[EnvSource(environ=ENV)]))

            async def main():
                async with engine:
                    services = {
                        "catalog": engine.get(CatalogProtocol),
                        "terminal": engine.get(TerminalProtocol),
                    }

                    async def call(module, method, path, **arguments):
                        router = getattr(api, f"{module}_routes").router
                        function, _ = router.routes[(method, path)]
                        wanted = inspect.signature(function).parameters
                        given = {"service": services[module], "owner": "demo", **arguments}
                        return await function(**{k: v for k, v in given.items() if k in wanted})

                    return await body(api, call, engine)

            return asyncio.run(main())

    test.__name__, test.__doc__ = body.__name__, body.__doc__
    return test


def table(router):
    return {key: options.get("status_code", 200) for key, (_, options) in router.routes.items()}


async def browse(call, **filters):
    arguments = {"q": "", "tag": None, "level": None, "needs": None, "limit": None, "offset": 0}
    return await call("catalog", "GET", "/catalog", **{**arguments, **filters})


async def type_line(api, call, session, line):
    body = api.schemas.ExecIn(line=line)
    return await call("terminal", "POST", SESSION + "/exec", session_id=session, body=body)


async def open_terminal(call):
    return await call("terminal", "POST", SESSIONS, body=None)


# -- the route tables -----------------------------------------------------------------------
@served
async def test_the_catalog_and_terminal_route_tables_are_exactly_these(api, call, engine):
    assert table(api.catalog_routes.router) == {
        ("GET", "/catalog"): 200,
        ("GET", "/catalog/tags"): 200,
        ("GET", "/catalog/status"): 200,
        ("GET", "/catalog/{entry_id}"): 200,
        ("POST", "/catalog/{entry_id}/inject"): 201,
    }
    assert table(api.terminal_routes.router) == {
        ("GET", "/terminal/sessions"): 200,
        ("POST", "/terminal/sessions"): 201,
        ("GET", "/terminal/sessions/{session_id}"): 200,
        ("DELETE", "/terminal/sessions/{session_id}"): 204,
        ("POST", "/terminal/sessions/{session_id}/exec"): 200,
        ("GET", "/terminal/sessions/{session_id}/history"): 200,
        ("GET", "/terminal/commands"): 200,
        ("GET", "/terminal/status"): 200,
    }


@served
async def test_every_route_documents_itself(api, call, engine):
    for router in (api.catalog_routes.router, api.terminal_routes.router):
        for (method, path), (_function, options) in router.routes.items():
            assert options.get("summary"), f"{method} {path} has no summary"


@served
async def test_the_literal_catalog_paths_come_before_the_one_with_a_variable(api, call, engine):
    paths = [path for _, path in api.catalog_routes.router.routes]
    assert paths.index("/catalog/tags") < paths.index("/catalog/{entry_id}")
    assert paths.index("/catalog/status") < paths.index("/catalog/{entry_id}")


# -- the catalog ----------------------------------------------------------------------------
@served
async def test_browsing_passes_every_filter_through_and_pages_the_answer(api, call, engine):
    page = await browse(call, limit=4)
    assert (page["total"], page["limit"], page["offset"], len(page["items"])) == (13, 4, 0, 4)
    assert page["items"][0].keys() >= {"id", "title", "level", "needs", "tags", "cell_count"}
    narrowed = await browse(call, q="hash", tag="hashes", level="beginner", needs="pure")
    assert {item["level"] for item in narrowed["items"]} <= {"beginner"}
    json.dumps(page)


@served
async def test_a_bad_filter_raises_the_domain_error_the_app_turns_into_a_422(api, call, engine):
    with pytest.raises(InvalidCatalogRequestError):
        await browse(call, level="expert")


@served
async def test_tags_status_and_one_entry(api, call, engine):
    tags = await call("catalog", "GET", "/catalog/tags")
    assert tags[0] == {"tag": "derivation", "count": 9} and set(tags[0]) == {"tag", "count"}
    status = await call("catalog", "GET", "/catalog/status")
    assert (status["entries"], status["can_inject"], status["simulated_answers"]) == (13, True, 10)
    entry = await call("catalog", "GET", "/catalog/{entry_id}", entry_id="why-builds-differ")
    assert entry["diff"] == ["sample:hello", "sample:hello-patched"] and entry["cells"]
    with pytest.raises(EntryNotFoundError):
        await call("catalog", "GET", "/catalog/{entry_id}", entry_id="nope")


@served
async def test_injecting_without_a_body_makes_a_new_notebook(api, call, engine):
    done = await call("catalog", "POST", INJECT, entry_id="hashing", body=None)
    entry = next(e for e in ENTRIES if e.id == "hashing")
    assert done["created"] is True and done["entry"] == "hashing"
    assert len(done["cells"]) == len(entry.cells)
    notebook = await engine.get(NotebooksProtocol).get("demo", done["notebook_id"])
    assert notebook.title == entry.title and len(notebook.cells) == len(entry.cells)


@served
async def test_injecting_with_a_body_adds_to_a_notebook_at_an_index(api, call, engine):
    notebooks = engine.get(NotebooksProtocol)
    mine = await notebooks.create("demo", title="Mine")
    body = api.schemas.InjectIn(notebook_id=mine.id, index=0, revision=1)
    done = await call("catalog", "POST", INJECT, entry_id="hashing", body=body)
    assert (done["created"], done["revision"], done["notebook_id"]) == (False, 2, mine.id)
    entry = next(e for e in ENTRIES if e.id == "hashing")
    sources = [c.source for c in (await notebooks.get("demo", mine.id)).cells]
    assert sources == [c.source for c in entry.cells]
    stale = api.schemas.InjectIn(notebook_id=mine.id, revision=1)
    with pytest.raises(RevisionConflictError):  # the app answers 409
        await call("catalog", "POST", INJECT, entry_id="hashing", body=stale)
    unknown = api.schemas.InjectIn(notebook_id="missing")
    with pytest.raises(NotebookNotFoundError):
        await call("catalog", "POST", INJECT, entry_id="hashing", body=unknown)


@served
async def test_a_title_names_the_new_notebook(api, call, engine):
    body = api.schemas.InjectIn(title="My copy")
    done = await call("catalog", "POST", INJECT, entry_id="hashing", body=body)
    notebook = await engine.get(NotebooksProtocol).get("demo", done["notebook_id"])
    assert notebook.title == "My copy"


@served
async def test_an_injected_cell_runs_with_the_answer_the_catalog_taught(api, call, engine):
    done = await call("catalog", "POST", INJECT, entry_id="names-and-versions", body=None)
    notebooks = engine.get(NotebooksProtocol)
    entry = next(e for e in ENTRIES if e.id == "names-and-versions")
    expected = {c.source: c.expected for c in entry.cells if c.expected is not None}
    runnable = [c for c in done["cells"] if c["kind"] != "markdown" and c["source"] in expected]
    assert runnable
    for cell in runnable:
        ran = await notebooks.run_cell("demo", done["notebook_id"], cell["id"])
        assert ran.execution.stdout == expected[cell["source"]] and ran.execution.ok


# -- the terminal ---------------------------------------------------------------------------
@served
async def test_a_terminal_is_opened_listed_read_and_closed(api, call, engine):
    opened = await open_terminal(call)
    assert opened["prompt"] == "[demo@nixos:~]$ "
    assert opened["mode"] == "shell" and opened["commands"] == 0
    named = await call("terminal", "POST", SESSIONS, body=api.schemas.OpenIn(hostname="lab-1"))
    assert named["hostname"] == "lab-1"
    listing = await call("terminal", "GET", SESSIONS)
    assert [s["id"] for s in listing] == [opened["id"], named["id"]]
    one = await call("terminal", "GET", SESSION, session_id=opened["id"])
    # reading a session counts as using it, so only the time of last use has moved on
    assert {k: v for k, v in one.items() if k != "last_used_at"} == {
        k: v for k, v in opened.items() if k != "last_used_at"
    }
    assert one["last_used_at"] >= opened["last_used_at"]
    gone = await call("terminal", "DELETE", SESSION, session_id=opened["id"])
    assert gone.status_code == 204 and not gone.content
    with pytest.raises(SessionNotFoundError):
        await call("terminal", "GET", SESSION, session_id=opened["id"])


@served
async def test_a_bad_host_name_raises_the_error_the_app_turns_into_a_422(api, call, engine):
    with pytest.raises(InvalidSessionRequestError):
        await call("terminal", "POST", SESSIONS, body=api.schemas.OpenIn(hostname="bad name"))


@served
async def test_a_line_is_answered_with_output_status_and_the_next_prompt(api, call, engine):
    session = (await open_terminal(call))["id"]
    ok = await type_line(api, call, session, "mkdir work && cd work && echo here")
    assert (ok["stdout"], ok["exit_code"], ok["ok"], ok["ended"]) == ("here\n", 0, True, False)
    assert (ok["cwd"], ok["prompt"]) == ("/home/demo/work", "[demo@nixos:~/work]$ ")
    failed = await type_line(api, call, session, "nonesuch")
    assert (failed["exit_code"], failed["ok"]) == (127, False)
    assert failed["stderr"] == "bash: nonesuch: command not found\n"
    value = await type_line(api, call, session, "nix eval --expr '1 + 1'")  # the real runner
    assert value["stdout"] == "2\n"
    json.dumps(ok)


@served
async def test_a_line_that_cannot_be_accepted_raises_before_anything_runs(api, call, engine):
    session = (await open_terminal(call))["id"]
    with pytest.raises(InvalidCommandLineError):
        await type_line(api, call, session, "x" * 10_000)
    with pytest.raises(SessionNotFoundError):
        await type_line(api, call, "nope", "ls")


@served
async def test_exit_ends_the_session_and_says_so(api, call, engine):
    session = (await open_terminal(call))["id"]
    turn = await type_line(api, call, session, "exit")
    assert turn["ended"] is True
    assert await call("terminal", "GET", SESSIONS) == []


@served
async def test_history_lists_what_was_typed_and_can_be_limited(api, call, engine):
    session = (await open_terminal(call))["id"]
    for line in ("echo one", "false", "echo three"):
        await type_line(api, call, session, line)
    path = SESSION + "/history"
    everything = await call("terminal", "GET", path, session_id=session, limit=None)
    assert [(e["number"], e["line"], e["exit_code"]) for e in everything] == [
        (1, "echo one", 0),
        (2, "false", 1),
        (3, "echo three", 0),
    ]
    last_two = await call("terminal", "GET", path, session_id=session, limit=2)
    assert [e["line"] for e in last_two] == ["false", "echo three"]


@served
async def test_the_commands_and_the_status_are_plain_data(api, call, engine):
    commands = await call("terminal", "GET", "/terminal/commands")
    assert len(commands) == 36 and set(commands[0]) == {"name", "group", "summary", "usage"}
    assert {"ls", "nix", "nixos-rebuild"} <= {c["name"] for c in commands}
    status = await call("terminal", "GET", "/terminal/status")
    assert status == {
        "sessions": 0,
        "max_sessions": 8,
        "commands": 36,
        "packages": 30,
        "eval_available": True,
    }


# -- the request bodies ---------------------------------------------------------------------
@served
async def test_the_bodies_have_sensible_defaults(api, call, engine):
    inject = api.schemas.InjectIn()
    assert (inject.notebook_id, inject.index, inject.revision, inject.title) == (None,) * 4
    assert api.schemas.OpenIn().hostname is None
    assert api.schemas.ExecIn(line="ls").line == "ls"


# -- the app's composition ------------------------------------------------------------------
@served
async def test_the_app_includes_both_routers_and_a_handler_for_each_new_family(api, call, engine):
    from nixstudio.catalog import CatalogError
    from nixstudio.terminal import TerminalError

    app = api.app.create_app(api.app.build_engine(SettingsApi(sources=[EnvSource(environ=ENV)])))
    routers = [router for router, _prefix in app.routers]
    assert api.catalog_routes.router in routers and api.terminal_routes.router in routers
    assert {CatalogError, TerminalError} <= set(app.handlers)


@served
async def test_the_apps_engine_teaches_the_simulated_runner_the_catalogs_answers(api, call, engine):
    from nixstudio.runner import RunnerProtocol, RunRequest

    entry = next(e for e in ENTRIES if e.id == "names-and-versions")
    cell = next(c for c in entry.cells if c.expected is not None and not c.json_output)
    result = await engine.get(RunnerProtocol).run(RunRequest(cell.source))
    assert (result.stdout, result.runner) == (cell.expected, "simulated")
