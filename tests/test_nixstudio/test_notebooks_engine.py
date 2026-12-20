"""Notebooks as an engine extension: wiring, configuration, persistence, replaceable parts."""

import asyncio

import pytest

from arche.core import Status
from arche.engine import LifecycleError, MissingDependencyError
from arche.engine.presets import standard
from arche.ext.database import DatabaseApi, DatabaseProtocol
from arche.settings import EnvSource, SettingsApi
from nixstudio.notebooks import (
    MODULE,
    Cell,
    CellDraft,
    CellType,
    NotebookDraft,
    NotebooksApi,
    NotebooksConfig,
    NotebooksProtocol,
    NotebooksSettings,
    SqliteNotebookStore,
)
from nixstudio.runner import RunnerApi, RunnerProtocol


def run(coro):
    return asyncio.run(coro)


def build(env=None, *, runner=True, notebooks=None, database=None):
    environ = {
        "ARCHE_LOG_CONSOLE": "false",
        "ARCHE_DB_PATH": ":memory:",
        "ARCHE_RUNNER_MODE": "simulated",
        **(env or {}),
    }
    settings_api = SettingsApi(sources=[EnvSource(environ=environ)])
    engine = standard(settings=settings_api).use(database or DatabaseApi())
    if runner:
        engine.use(RunnerApi())
    engine.use(notebooks or NotebooksApi())
    return engine, settings_api


# -- wiring -------------------------------------------------------------------------------
def test_the_module_declares_what_it_provides_needs_and_may_use():
    spec = NotebooksApi.spec
    assert spec.provides == (NotebooksProtocol,)
    assert spec.requires == (DatabaseProtocol,)
    assert RunnerProtocol in spec.optional and NotebooksSettings in spec.optional
    assert NotebooksApi.sections == ((NotebooksConfig, NotebooksSettings),)


def test_the_engine_starts_storage_and_the_runner_before_notebooks():
    engine, settings_api = build()
    plan = engine.wire()
    order = plan.order
    assert order.index("arche.ext.database") < order.index("nixstudio.notebooks")
    assert order.index("nixstudio.runner") < order.index("nixstudio.notebooks")
    keys = {s.key for s in settings_api.settings.specs() if s.key.startswith("notebooks_")}
    assert len(keys) == 13 and {"notebooks_max_cells", "notebooks_store_outputs"} <= keys


def test_every_reserved_key_has_a_sensible_default_and_a_description():
    specs = NotebooksConfig.specs()
    assert all(spec.doc for spec in specs)
    assert {s.key: s.default for s in specs}["notebooks_max_cells"] == 500


def test_without_a_database_the_engine_refuses_to_wire():
    engine = standard(settings=SettingsApi(sources=[EnvSource(environ={})])).use(NotebooksApi())
    with pytest.raises((MissingDependencyError, LifecycleError)):
        engine.wire()


def test_the_notebooks_schema_is_applied_when_the_engine_starts():
    engine, _ = build()

    async def main():
        async with engine:
            database = engine.get(DatabaseProtocol)
            names = {
                r[0]
                for r in database.read()
                .__enter__()
                .execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            }
            return database.schema_version(MODULE), names

    version, names = run(main())
    assert version == 1 and {"notebooks", "cells", "notebook_tags"} <= names


# -- configuration ------------------------------------------------------------------------
def test_the_environment_configures_the_limits_and_settings_can_change_them_live():
    engine, settings_api = build({"ARCHE_NOTEBOOKS_MAX_CELLS": "1"})

    async def main():
        async with engine:
            svc = engine.get(NotebooksProtocol)
            await svc.create("o", cells=[CellDraft()])
            with pytest.raises(Exception, match="2 cells"):
                await svc.create("o", cells=[CellDraft(), CellDraft()])
            settings_api.settings.set("notebooks_max_cells", 2)
            await svc.create("o", cells=[CellDraft(), CellDraft()])

    run(main())


def test_invalid_values_are_refused_by_settings_before_the_module_sees_them():
    engine, settings_api = build()

    async def main():
        async with engine:
            for key, bad in [("notebooks_max_cells", 0), ("notebooks_max_page_size", "many")]:
                with pytest.raises(ValueError, match=key):
                    settings_api.settings.set(key, bad)

    run(main())


# -- health -------------------------------------------------------------------------------
def test_health_reports_counts_schema_and_whether_cells_can_run():
    engine, _ = build()

    async def main():
        async with engine:
            svc = engine.get(NotebooksProtocol)
            await svc.create("o", cells=[CellDraft(), CellDraft()])
            await svc.create("o")
            return (await engine.health()).components["nixstudio.notebooks"]

    health = run(main())
    assert health.status is Status.OK
    assert dict(health.data) == {"notebooks": 2, "cells": 2, "schema": 1, "can_run": True}


def test_health_says_so_when_there_is_no_runner():
    engine, _ = build(runner=False)

    async def main():
        async with engine:
            return (await engine.health()).components["nixstudio.notebooks"]

    assert run(main()).data["can_run"] is False


# -- persistence --------------------------------------------------------------------------
def test_notebooks_survive_a_restart_and_the_schema_is_not_applied_twice(tmp_path):
    path = str(tmp_path / "studio.sqlite3")

    async def first():
        engine, _ = build({"ARCHE_DB_PATH": path})
        async with engine:
            svc = engine.get(NotebooksProtocol)
            notebook = await svc.create(
                "o", title="Persistent", tags=["a"], cells=[CellDraft(CellType.NIX, "1 + 1")]
            )
            await svc.run_cell("o", notebook.id, notebook.cells[0].id)
            return notebook.id

    async def second(notebook_id):
        engine, _ = build({"ARCHE_DB_PATH": path})
        async with engine:
            svc = engine.get(NotebooksProtocol)
            notebook = await svc.get("o", notebook_id)
            database = engine.get(DatabaseProtocol)
            return notebook, [(m.module, m.version) for m in database.applied_migrations()]

    notebook_id = run(first())
    notebook, applied = run(second(notebook_id))
    assert (notebook.title, notebook.tags) == ("Persistent", ("a",))
    assert notebook.cells[0].outputs[0].text == "2\n" and notebook.cells[0].execution_count == 1
    assert applied == [(MODULE, 1)]


# -- replaceable parts --------------------------------------------------------------------
class CountingStore:
    """Wraps the sqlite store: proves the service only talks to the ``NotebookStore`` port."""

    def __init__(self, inner):
        self.inner, self.calls = inner, []

    def __getattr__(self, name):
        method = getattr(self.inner, name)

        def call(*args, **kwargs):
            self.calls.append(name)
            return method(*args, **kwargs)

        return call


def test_the_storage_can_be_replaced_through_the_port():
    stores = []

    def factory(database):
        stores.append(CountingStore(SqliteNotebookStore(database)))
        return stores[-1]

    engine, _ = build(notebooks=NotebooksApi(store_factory=factory))

    async def main():
        async with engine:
            svc = engine.get(NotebooksProtocol)
            notebook = await svc.create("o", cells=[CellDraft()])
            await svc.get("o", notebook.id)

    run(main())
    assert len(stores) == 1 and {"create", "load", "count"} <= set(stores[0].calls)


class Upper:
    """A tiny extra format: shows a new format needs no change to the service."""

    name, extension, media_type, description = "upper", ".up", "text/plain", "shouting"

    def dumps(self, notebook):
        return "\n".join(c.source.upper() for c in notebook.cells)

    def loads(self, text):
        return NotebookDraft(
            cells=tuple(CellDraft(CellType.NIX, line) for line in text.splitlines())
        )

    def sniff(self, text):
        return True


def test_formats_can_be_replaced_and_the_last_one_is_the_catch_all():
    engine, _ = build(notebooks=NotebooksApi(formats=[Upper()]))

    async def main():
        async with engine:
            svc = engine.get(NotebooksProtocol)
            notebook, _ = await svc.import_notebook("o", "one\ntwo")
            exported = await svc.export("o", notebook.id, "upper")
            return [f.name for f in svc.formats()], exported.filename, exported.content

    assert run(main()) == (["upper"], "Imported-notebook.up", "ONE\nTWO")


def test_a_late_runner_is_picked_up_without_rebuilding_the_service():
    api = NotebooksApi()
    service = api.service
    assert service is api.service  # one service, however often it is asked for

    class Runner:
        async def run(self, request):
            raise AssertionError("not called")

    api.connect({RunnerProtocol: Runner()})
    assert api.service is service and service._runner is not None


def test_connecting_twice_does_not_register_the_schema_twice():
    database = DatabaseApi()
    notebooks = NotebooksApi()
    deps = {DatabaseProtocol: database.service}
    notebooks.connect(deps)
    notebooks.connect(deps)
    assert [m for m in database.service._registry] == [MODULE]


def test_cell_dataclass_defaults_are_a_runnable_nix_cell():
    cell = Cell("x", CellType.NIX, "1")
    assert (cell.mode.value, cell.json_output, cell.outputs, cell.last_run) == (
        "eval",
        False,
        (),
        None,
    )


# -- the project's arche.toml -------------------------------------------------------------
def test_the_toml_sections_documented_for_users_really_configure_the_modules(tmp_path):
    from arche.settings import FileSource

    config = tmp_path / "arche.toml"
    config.write_text(
        '[db]\npath = ":memory:"\nwal = false\n\n'
        "[notebooks]\nmax_cells = 7\nstore_outputs = false\n\n"
        '[runner]\nmode = "simulated"\n',
        encoding="utf-8",
    )
    settings_api = SettingsApi(sources=[FileSource(config)])
    engine = standard(settings=settings_api).use(DatabaseApi()).use(RunnerApi()).use(NotebooksApi())

    async def main():
        async with engine:
            database = engine.get(DatabaseProtocol)
            from arche.ext.database import DatabaseSettings

            db_settings = engine.get(DatabaseSettings)
            nb_settings = engine.get(NotebooksSettings)
            return (
                db_settings.db_path,
                db_settings.db_wal,
                nb_settings.notebooks_max_cells,
                nb_settings.notebooks_store_outputs,
                database.is_open,
            )

    assert run(main()) == (":memory:", False, 7, False, True)
