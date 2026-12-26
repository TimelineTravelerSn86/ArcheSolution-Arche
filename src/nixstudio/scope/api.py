"""The connector of nixstudio.scope: what it provides, needs and reports."""

from __future__ import annotations

from collections.abc import Mapping

from arche.core import Connector, Health, ModuleSpec, SettingsSwitch
from nixstudio.scope._meta import NAME, VERSION
from nixstudio.scope.properties import ScopeConfig
from nixstudio.scope.protocols import ScopeProtocol, ScopeSettings
from nixstudio.scope.service import ScopeService


class ScopeApi(Connector):
    spec = ModuleSpec(
        name=NAME, version=VERSION, provides=(ScopeProtocol,), optional=(ScopeSettings,)
    )
    sections = ((ScopeConfig, ScopeSettings),)

    def __init__(self, settings: object | None = None) -> None:
        self._explicit = settings is not None
        self._switch = SettingsSwitch(settings)
        self._service: ScopeService | None = None

    @property
    def service(self) -> ScopeService:
        if self._service is None:
            self._service = ScopeService(ScopeConfig(self._switch))
        return self._service

    def connect(self, dependencies: Mapping[type, object]) -> None:
        settings = dependencies.get(ScopeSettings)
        if settings is not None and not self._explicit:
            self._switch.point_to(settings)

    def provided(self) -> Mapping[type, object]:
        return {ScopeProtocol: self.service}

    def health(self) -> Health:
        return Health.ok(enabled=self.service.enabled)
