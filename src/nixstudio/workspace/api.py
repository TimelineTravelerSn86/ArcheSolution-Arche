"""Connection point of ``nixstudio.workspace``."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from arche.core import Connector, Health, ModuleSpec, SettingsSwitch
from nixstudio.workspace._meta import NAME, VERSION
from nixstudio.workspace.properties import WorkspaceConfig
from nixstudio.workspace.protocols import WorkspaceProtocol, WorkspaceSettings
from nixstudio.workspace.service import WorkspaceService


class WorkspaceApi(Connector):
    spec = ModuleSpec(
        name=NAME, version=VERSION, provides=(WorkspaceProtocol,), optional=(WorkspaceSettings,)
    )
    sections = ((WorkspaceConfig, WorkspaceSettings),)

    def __init__(self, settings: object | None = None, *, sandbox: Any = None) -> None:
        self._explicit = settings is not None
        self._switch = SettingsSwitch(settings)
        self._sandbox = sandbox
        self._service: WorkspaceService | None = None

    @property
    def service(self) -> WorkspaceService:
        if self._service is None:
            self._service = WorkspaceService(WorkspaceConfig(self._switch), self._sandbox)
        return self._service

    def provided(self) -> Mapping[type, object]:
        return {WorkspaceProtocol: self.service}

    def connect(self, dependencies: Mapping[type, object]) -> None:
        settings = dependencies.get(WorkspaceSettings)
        if settings is not None and not self._explicit:
            self._switch.point_to(settings)

    def health(self) -> Health:
        service = self.service
        return Health.ok(
            docker=service.sandbox.available(),
            sessions=len(service.shells),
            running=len(service.running),
        )

    async def start(self) -> None:
        self.service.watch_disk()

    async def stop(self) -> None:
        if self._service is not None:
            await self._service.shutdown()
