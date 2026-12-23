"""The connector of arche.limits: what it provides, needs and reports."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Mapping
from typing import cast

from arche.core import Connector, Health, ModuleSpec, SettingsSwitch
from arche.ext.database import DatabaseProtocol
from arche.limits._meta import NAME, VERSION
from arche.limits.adapters.database import MIGRATIONS, MODULE, DatabaseBuckets
from arche.limits.models import Rule
from arche.limits.properties import LimitsConfig
from arche.limits.protocols import LimitsProtocol, LimitsSettings
from arche.limits.service import LimitsService
from arche.logging.protocols import LoggerProtocol
from arche.telemetry import TelemetryProtocol


class LimitsApi(Connector):
    spec = ModuleSpec(
        name=NAME,
        version=VERSION,
        provides=(LimitsProtocol,),
        optional=(LimitsSettings, LoggerProtocol, TelemetryProtocol, DatabaseProtocol),
    )
    sections = ((LimitsConfig, LimitsSettings),)

    def __init__(
        self,
        settings: LimitsSettings | object | None = None,
        *,
        rules: Iterable[Rule] = (),
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._explicit = settings is not None
        self._switch = SettingsSwitch(settings)
        self._rules = tuple(rules)
        self._clock = clock
        self._logger: LoggerProtocol | None = None
        self._telemetry: TelemetryProtocol | None = None
        self._database: DatabaseProtocol | None = None
        self._service: LimitsService | None = None

    @property
    def service(self) -> LimitsService:
        """Built on first use; building it starts nothing."""
        if self._service is None:
            service = LimitsService(
                LimitsConfig(self._switch), clock=self._clock, rules=self._rules
            )
            if self._logger is not None:
                service.attach_logger(self._logger.child("limits"))
            if self._telemetry is not None:
                service.use_telemetry(self._telemetry)
            if self._database is not None:
                service.use_shared_store(self._buckets(service))
            self._service = service
        return self._service

    def _buckets(self, service: LimitsService) -> DatabaseBuckets:
        assert self._database is not None
        return DatabaseBuckets(self._database, lambda: service.max_keys)

    def connect(self, dependencies: Mapping[type, object]) -> None:
        if not self._explicit:
            settings = dependencies.get(LimitsSettings)
            if settings is not None:
                self._switch.point_to(settings)
        logger = dependencies.get(LoggerProtocol)
        if logger is not None:
            self._logger = cast(LoggerProtocol, logger)
            if self._service is not None:
                self._service.attach_logger(self._logger.child("limits"))
        telemetry = dependencies.get(TelemetryProtocol)
        if telemetry is not None:
            self._telemetry = cast(TelemetryProtocol, telemetry)
            if self._service is not None:
                self._service.use_telemetry(self._telemetry)
        database = dependencies.get(DatabaseProtocol)
        if database is not None:
            self._database = cast(DatabaseProtocol, database)
            self._database.register_migrations(MODULE, MIGRATIONS)  # a small table, always there
            if self._service is not None:
                self._service.use_shared_store(self._buckets(self._service))

    def provided(self) -> Mapping[type, object]:
        return {LimitsProtocol: self.service}

    async def start(self) -> None:
        self.service.announce()

    def health(self) -> Health:
        status = self.service.status()
        data = status.to_dict()
        if status.unknown_overrides:
            names = ", ".join(status.unknown_overrides)
            message = f"limits_overrides names rules that do not exist: {names}"
            return Health.degraded(message, **data)
        if (problem := self.service.shared_problem) is not None:
            return Health.degraded(problem, **data)
        if status.lossy_recently:
            return Health.degraded("the key table is full: raise limits_max_keys", **data)
        return Health.ok(f"{status.allowed} admitted, {status.denied} refused", **data)
