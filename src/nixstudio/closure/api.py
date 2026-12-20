"""The module's port: provides closure analysis; may use settings, logging, nix and the pool."""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from arche.core import Connector, Health, ModuleSpec, SettingsSwitch
from arche.logging.protocols import LoggerProtocol
from arche.pool.protocols import PoolProtocol
from nixstudio.closure._meta import NAME, VERSION
from nixstudio.closure.properties import ClosureConfig
from nixstudio.closure.protocols import ClosureProtocol, ClosureSettings
from nixstudio.closure.service import ClosureService
from nixstudio.nix import NixProtocol


class ClosureApi(Connector):
    """Connection point of ``nixstudio.closure``.

    Everything is optional: with no nix it still analyses pasted ``nix path-info`` output and the
    built-in samples; with no pool it analyses on a plain worker thread."""

    spec = ModuleSpec(
        name=NAME,
        version=VERSION,
        provides=(ClosureProtocol,),
        optional=(ClosureSettings, LoggerProtocol, NixProtocol, PoolProtocol),
        deferred=(NixProtocol, PoolProtocol),  # used when a closure is analysed
    )
    sections = ((ClosureConfig, ClosureSettings),)

    def __init__(self, settings: ClosureSettings | object | None = None) -> None:
        self._explicit = settings is not None
        self._switch = SettingsSwitch(settings)
        self._logger: LoggerProtocol | None = None
        self._nix: NixProtocol | None = None
        self._pool: PoolProtocol | None = None
        self._service: ClosureService | None = None

    @property
    def service(self) -> ClosureService:
        if self._service is None:
            service = ClosureService(ClosureConfig(self._switch), nix=self._nix, pool=self._pool)
            if self._logger is not None:
                service.attach_logger(self._logger.child("closure"))
            self._service = service
        return self._service

    def connect(self, dependencies: Mapping[type, object]) -> None:
        if not self._explicit:
            settings = dependencies.get(ClosureSettings)
            if settings is not None:
                self._switch.point_to(settings)
        logger = dependencies.get(LoggerProtocol)
        if logger is not None:
            self._logger = cast(LoggerProtocol, logger)
            if self._service is not None:
                self._service.attach_logger(self._logger.child("closure"))
        nix = dependencies.get(NixProtocol)
        if nix is not None:
            self._nix = cast(NixProtocol, nix)
            if self._service is not None:
                self._service.use_nix(self._nix)
        pool = dependencies.get(PoolProtocol)
        if pool is not None:
            self._pool = cast(PoolProtocol, pool)
            if self._service is not None:
                self._service.use_pool(self._pool)

    def provided(self) -> Mapping[type, object]:
        return {ClosureProtocol: self.service}

    def health(self) -> Health:
        status = self.service.status()
        return Health.ok(
            nix=status.nix_available,
            samples=len(status.samples),
            cached=status.cached,
            installables=status.installables_allowed,
        )
