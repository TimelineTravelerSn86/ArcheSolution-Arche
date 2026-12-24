"""Connection point of ``nixstudio.workspace``."""

from __future__ import annotations

from arche.core import Connector, ModuleSpec, SettingsSwitch
from nixstudio.workspace._meta import NAME, VERSION
from nixstudio.workspace.properties import WorkspaceConfig
from nixstudio.workspace.protocols import WorkspaceProtocol, WorkspaceSettings
from nixstudio.workspace.service import WorkspaceService


class WorkspaceApi(Connector):
    spec = ModuleSpec(
        name=NAME, version=VERSION, provides=(WorkspaceProtocol,), optional=(WorkspaceSettings,)
    )
    sections = ((WorkspaceConfig, WorkspaceSettings),)

    def __init__(self, settings: object | None = None, *, sandbox=None) -> None:
        self._explicit = settings is not None
        self._switch = SettingsSwitch(settings)
        self._sandbox = sandbox
        self._service: WorkspaceService | None = None

    @property
    def service(self) -> WorkspaceService:
        if self._service is None:
            self._service = WorkspaceService(WorkspaceConfig(self._switch), self._sandbox)
        return self._service

    def provided(self):
        return {WorkspaceProtocol: self.service}

    def connect(self, dependencies) -> None:
        settings = dependencies.get(WorkspaceSettings)
        if settings is not None and not self._explicit:
            self._switch.point_to(settings)
