"""The module's port: provides notebooks; needs the database; may use settings, logs, a runner."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import cast

from arche.core import Connector, Health, ModuleSpec, SettingsSwitch
from arche.ext.database import DatabaseProtocol
from arche.logging.protocols import LoggerProtocol
from nixstudio.notebooks._meta import NAME, VERSION
from nixstudio.notebooks.formats import builtin_formats
from nixstudio.notebooks.migrations import MIGRATIONS, MODULE
from nixstudio.notebooks.properties import NotebooksConfig
from nixstudio.notebooks.protocols import (
    NotebookFormat,
    NotebooksProtocol,
    NotebooksSettings,
    NotebookStore,
)
from nixstudio.notebooks.service import NotebookService
from nixstudio.notebooks.store import SqliteNotebookStore
from nixstudio.runner import RunnerProtocol
from nixstudio.scope.protocols import ScopeProtocol


class NotebooksApi(Connector):
    """Connection point of ``nixstudio.notebooks``.

    ``DatabaseProtocol`` is required: the engine starts the database first, so the notebook
    tables exist by the time this module starts. The runner is optional; without it everything
    works except running a stored cell. ``formats`` replaces the built-in import/export formats
    (the last one is the catch-all that accepts any text, as the ``.nix`` format does) and
    ``store_factory`` replaces the sqlite storage (it is given the database to build on).
    """

    spec = ModuleSpec(
        name=NAME,
        version=VERSION,
        provides=(NotebooksProtocol,),
        requires=(DatabaseProtocol,),
        optional=(NotebooksSettings, LoggerProtocol, RunnerProtocol, ScopeProtocol),
        deferred=(RunnerProtocol, ScopeProtocol),  # used when a cell runs
    )
    sections = ((NotebooksConfig, NotebooksSettings),)

    def __init__(
        self,
        settings: NotebooksSettings | object | None = None,
        *,
        formats: Sequence[NotebookFormat] | None = None,
        store_factory: Callable[[DatabaseProtocol], NotebookStore] | None = None,
    ) -> None:
        self._explicit = settings is not None
        self._switch = SettingsSwitch(settings)
        self._formats = tuple(formats) if formats is not None else builtin_formats()
        self._store_factory = store_factory or SqliteNotebookStore
        self._database: DatabaseProtocol | None = None
        self._logger: LoggerProtocol | None = None
        self._runner: RunnerProtocol | None = None
        self._scope: ScopeProtocol | None = None
        self._service: NotebookService | None = None

    @property
    def service(self) -> NotebookService:
        """Built on first use; building it touches no storage."""
        if self._service is None:
            service = NotebookService(NotebooksConfig(self._switch), self._formats)
            if self._database is not None:
                service.use_storage(self._database, self._store_factory(self._database))
            service.use_runner(self._runner)
            service.use_scope(self._scope)
            if self._logger is not None:
                service.attach_logger(self._logger.child("notebooks"))
            self._service = service
        return self._service

    def connect(self, dependencies: Mapping[type, object]) -> None:
        if not self._explicit:
            settings = dependencies.get(NotebooksSettings)
            if settings is not None:
                self._switch.point_to(settings)
        database = dependencies.get(DatabaseProtocol)
        if database is not None and database is not self._database:
            self._database = cast(DatabaseProtocol, database)
            self._database.register_migrations(MODULE, MIGRATIONS)
            if self._service is not None:
                self._service.use_storage(self._database, self._store_factory(self._database))
        logger = dependencies.get(LoggerProtocol)
        if logger is not None:
            self._logger = cast(LoggerProtocol, logger)
            if self._service is not None:
                self._service.attach_logger(self._logger.child("notebooks"))
        runner = dependencies.get(RunnerProtocol)
        if runner is not None:
            self._runner = cast(RunnerProtocol, runner)
            if self._service is not None:
                self._service.use_runner(self._runner)
        scope = dependencies.get(ScopeProtocol)
        if scope is not None:
            self._scope = cast(ScopeProtocol, scope)
            if self._service is not None:
                self._service.use_scope(self._scope)

    def provided(self) -> Mapping[type, object]:
        return {NotebooksProtocol: self.service}

    def health(self) -> Health:
        if self._database is None:
            return Health.down("the database is not connected")
        stats = self.service.stats()
        return Health.ok(
            notebooks=stats.notebooks,
            cells=stats.cells,
            schema=self._database.schema_version(MODULE),
            can_run=self._runner is not None,
        )
