"""The module's port: provides the Nix command line; may use settings and logging."""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from arche.core import Connector, Health, ModuleSpec, SettingsSwitch
from arche.logging.protocols import LoggerProtocol
from nixstudio.nix._meta import NAME, VERSION
from nixstudio.nix.properties import NixConfig
from nixstudio.nix.protocols import NixProtocol, NixSettings
from nixstudio.nix.service import NixCli


class NixApi(Connector):
    """Connection point of ``nixstudio.nix``.

    Not having nix installed is normal (a laptop without it, a CI box): the extension still
    starts, ``/health`` says ``available: false``, and modules that use it fall back to what
    they can do without it."""

    spec = ModuleSpec(
        name=NAME,
        version=VERSION,
        provides=(NixProtocol,),
        optional=(NixSettings, LoggerProtocol),
    )
    sections = ((NixConfig, NixSettings),)

    def __init__(self, settings: NixSettings | object | None = None) -> None:
        self._explicit = settings is not None
        self._switch = SettingsSwitch(settings)
        self._logger: LoggerProtocol | None = None
        self._service: NixCli | None = None

    @property
    def service(self) -> NixCli:
        if self._service is None:
            service = NixCli(NixConfig(self._switch))
            if self._logger is not None:
                service.attach_logger(self._logger.child("nix"))
            self._service = service
        return self._service

    def connect(self, dependencies: Mapping[type, object]) -> None:
        if not self._explicit:
            settings = dependencies.get(NixSettings)
            if settings is not None:
                self._switch.point_to(settings)
        logger = dependencies.get(LoggerProtocol)
        if logger is not None:
            self._logger = cast(LoggerProtocol, logger)
            if self._service is not None:
                self._service.attach_logger(self._logger.child("nix"))

    def provided(self) -> Mapping[type, object]:
        return {NixProtocol: self.service}

    async def start(self) -> None:
        await self.service.probe()

    def health(self) -> Health:
        return self.service.health()
