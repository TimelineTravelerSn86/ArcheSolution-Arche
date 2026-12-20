"""The module's port: provides the catalog; may use settings, logging and the notebooks module."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import cast

from arche.core import Connector, Health, ModuleSpec, SettingsSwitch
from arche.logging.protocols import LoggerProtocol
from nixstudio.catalog._meta import NAME, VERSION
from nixstudio.catalog.builtin import BuiltinSource
from nixstudio.catalog.properties import CatalogConfig
from nixstudio.catalog.protocols import CatalogProtocol, CatalogSettings, CatalogSource
from nixstudio.catalog.service import CatalogService
from nixstudio.notebooks import NotebooksProtocol


class CatalogApi(Connector):
    """Connection point of ``nixstudio.catalog``.

    Everything is optional: without the notebooks module the catalog can still be browsed, it
    just cannot inject. ``sources`` replaces the built-in curated entries; the same id in two
    sources is an error, so one cannot silently shadow another.
    """

    spec = ModuleSpec(
        name=NAME,
        version=VERSION,
        provides=(CatalogProtocol,),
        optional=(CatalogSettings, LoggerProtocol, NotebooksProtocol),
        deferred=(NotebooksProtocol,),  # used when an entry is injected
    )
    sections = ((CatalogConfig, CatalogSettings),)

    def __init__(
        self,
        settings: CatalogSettings | object | None = None,
        *,
        sources: Sequence[CatalogSource] | None = None,
    ) -> None:
        self._explicit = settings is not None
        self._switch = SettingsSwitch(settings)
        self._sources = tuple(sources) if sources is not None else (BuiltinSource(),)
        self._logger: LoggerProtocol | None = None
        self._notebooks: NotebooksProtocol | None = None
        self._service: CatalogService | None = None

    @property
    def service(self) -> CatalogService:
        """Built on first use; building it validates every entry."""
        if self._service is None:
            service = CatalogService(
                CatalogConfig(self._switch), self._sources, notebooks=self._notebooks
            )
            if self._logger is not None:
                service.attach_logger(self._logger.child("catalog"))
            self._service = service
        return self._service

    def connect(self, dependencies: Mapping[type, object]) -> None:
        if not self._explicit:
            settings = dependencies.get(CatalogSettings)
            if settings is not None:
                self._switch.point_to(settings)
        logger = dependencies.get(LoggerProtocol)
        if logger is not None:
            self._logger = cast(LoggerProtocol, logger)
            if self._service is not None:
                self._service.attach_logger(self._logger.child("catalog"))
        notebooks = dependencies.get(NotebooksProtocol)
        if notebooks is not None:
            self._notebooks = cast(NotebooksProtocol, notebooks)
            if self._service is not None:
                self._service.use_notebooks(self._notebooks)

    def provided(self) -> Mapping[type, object]:
        return {CatalogProtocol: self.service}

    def health(self) -> Health:
        status = self.service.status()
        return Health.ok(entries=status.entries, tags=status.tags, can_inject=status.can_inject)
