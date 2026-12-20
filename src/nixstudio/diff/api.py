"""The module's port: provides diffs; may use the closure module, nix, settings, logs, the pool."""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from arche.core import Connector, Health, ModuleSpec, SettingsSwitch
from arche.logging.protocols import LoggerProtocol
from arche.pool.protocols import PoolProtocol
from nixstudio.closure import ClosureProtocol
from nixstudio.diff._meta import NAME, VERSION
from nixstudio.diff.properties import DiffConfig
from nixstudio.diff.protocols import DiffProtocol, DiffSettings
from nixstudio.diff.service import DiffService
from nixstudio.nix import NixProtocol


class DiffApi(Connector):
    """Connection point of ``nixstudio.diff``.

    Derivation diffs need nothing but the data (pasted, a sample, or asked of nix). Closure diffs
    read their closures through ``ClosureProtocol`` and say so if it is not in the engine."""

    spec = ModuleSpec(
        name=NAME,
        version=VERSION,
        provides=(DiffProtocol,),
        optional=(DiffSettings, LoggerProtocol, NixProtocol, PoolProtocol, ClosureProtocol),
        deferred=(NixProtocol, PoolProtocol, ClosureProtocol),  # used when two builds are compared
    )
    sections = ((DiffConfig, DiffSettings),)

    def __init__(self, settings: DiffSettings | object | None = None) -> None:
        self._explicit = settings is not None
        self._switch = SettingsSwitch(settings)
        self._logger: LoggerProtocol | None = None
        self._nix: NixProtocol | None = None
        self._pool: PoolProtocol | None = None
        self._closure: ClosureProtocol | None = None
        self._service: DiffService | None = None

    @property
    def service(self) -> DiffService:
        if self._service is None:
            service = DiffService(
                DiffConfig(self._switch), closure=self._closure, nix=self._nix, pool=self._pool
            )
            if self._logger is not None:
                service.attach_logger(self._logger.child("diff"))
            self._service = service
        return self._service

    def connect(self, dependencies: Mapping[type, object]) -> None:
        if not self._explicit:
            settings = dependencies.get(DiffSettings)
            if settings is not None:
                self._switch.point_to(settings)
        logger = dependencies.get(LoggerProtocol)
        if logger is not None:
            self._logger = cast(LoggerProtocol, logger)
            if self._service is not None:
                self._service.attach_logger(self._logger.child("diff"))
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
        closure = dependencies.get(ClosureProtocol)
        if closure is not None:
            self._closure = cast(ClosureProtocol, closure)
            if self._service is not None:
                self._service.use_closure(self._closure)

    def provided(self) -> Mapping[type, object]:
        return {DiffProtocol: self.service}

    def health(self) -> Health:
        status = self.service.status()
        return Health.ok(
            nix=status.nix_available,
            samples=len(status.samples),
            closures=self._closure is not None,
        )
