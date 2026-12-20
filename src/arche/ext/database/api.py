"""The module's port: provides the database; receives settings, logging and the pool (optional)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from arche.core import Connector, Health, ModuleSpec, SettingsSwitch
from arche.ext.database._meta import NAME, VERSION
from arche.ext.database.properties import DatabaseConfig
from arche.ext.database.protocols import DatabaseProtocol, DatabaseSettings
from arche.ext.database.service import DatabaseService
from arche.logging.protocols import LoggerProtocol
from arche.pool.protocols import PoolProtocol


class DatabaseApi(Connector):
    """Connection point of ``arche.ext.database``.

    Modules that own tables ``connect`` to it, call ``register_migrations`` on the
    ``DatabaseProtocol`` they receive, and declare ``DatabaseProtocol`` in ``requires`` so the
    engine starts the database first: by the time their own ``start()`` runs, their schema
    exists.

    A second database needs its own settings (``db_*`` keys are shared):
    ``DatabaseApi(SimpleNamespace(db_path=...), name="analytics")``.
    """

    spec = ModuleSpec(
        name=NAME,
        version=VERSION,
        provides=(DatabaseProtocol,),
        optional=(DatabaseSettings, LoggerProtocol, PoolProtocol),
    )
    sections = ((DatabaseConfig, DatabaseSettings),)

    def __init__(
        self, settings: DatabaseSettings | object | None = None, *, name: str | None = None
    ) -> None:
        self.name = name
        self._explicit = settings is not None
        self._switch = SettingsSwitch(settings)
        self._logger: LoggerProtocol | None = None
        self._pool: PoolProtocol | None = None
        self._service: DatabaseService | None = None

    @property
    def service(self) -> DatabaseService:
        """Built on first use; building it opens nothing."""
        if self._service is None:
            service = DatabaseService(DatabaseConfig(self._switch), pool=self._pool)
            if self._logger is not None:
                service.attach_logger(self._logger.child(self._log_name()))
            self._service = service
        return self._service

    def _log_name(self) -> str:
        return f"database.{self.name}" if self.name else "database"

    def connect(self, dependencies: Mapping[type, object]) -> None:
        if not self._explicit:
            settings = dependencies.get(DatabaseSettings)
            if settings is not None:
                self._switch.point_to(settings)
        logger = dependencies.get(LoggerProtocol)
        if logger is not None:
            self._logger = cast(LoggerProtocol, logger)
            if self._service is not None:
                self._service.attach_logger(self._logger.child(self._log_name()))
        pool = dependencies.get(PoolProtocol)
        if pool is not None:
            self._pool = cast(PoolProtocol, pool)
            if self._service is not None:
                self._service.use_pool(self._pool)

    def provided(self) -> Mapping[type, object]:
        return {DatabaseProtocol: self.service}

    def start(self) -> None:
        service = self.service
        service.open()
        try:
            if DatabaseConfig(self._switch).auto_migrate:
                service.migrate()
            else:
                service.verify()
        except Exception:
            service.close()  # a failed start must not leave the file open
            raise

    def stop(self) -> None:
        if self._service is not None:
            self._service.close()

    def health(self) -> Health:
        return self.service.health()
