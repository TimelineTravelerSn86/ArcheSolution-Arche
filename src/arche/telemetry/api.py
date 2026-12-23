"""The connector of arche.telemetry: what it provides, needs and reports."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, cast

from arche.core import Connector, Health, ModuleSpec, SettingsSwitch
from arche.logging.protocols import LoggerProtocol
from arche.telemetry._meta import NAME, VERSION
from arche.telemetry.properties import TelemetryConfig
from arche.telemetry.protocols import TelemetryProtocol, TelemetrySettings
from arche.telemetry.service import TelemetryService
from arche.telemetry.tracing import Post


class TelemetryApi(Connector):
    spec = ModuleSpec(
        name=NAME,
        version=VERSION,
        provides=(TelemetryProtocol,),
        optional=(TelemetrySettings, LoggerProtocol),
    )
    sections = ((TelemetryConfig, TelemetrySettings),)

    def __init__(
        self,
        settings: TelemetrySettings | object | None = None,
        *,
        random_source: Callable[[], float] | None = None,
        post: Post | None = None,
    ) -> None:
        self._explicit = settings is not None
        self._switch = SettingsSwitch(settings)
        self._options: dict[str, Any] = {}
        if random_source is not None:
            self._options["random_source"] = random_source
        if post is not None:
            self._options["post"] = post
        self._logger: LoggerProtocol | None = None
        self._service: TelemetryService | None = None

    @property
    def service(self) -> TelemetryService:
        """Built on first use; building it starts nothing."""
        if self._service is None:
            service = TelemetryService(TelemetryConfig(self._switch), **self._options)
            if self._logger is not None:
                service.attach_logger(self._logger.child("telemetry"))
            self._service = service
        return self._service

    def connect(self, dependencies: Mapping[type, object]) -> None:
        if not self._explicit:
            settings = dependencies.get(TelemetrySettings)
            if settings is not None:
                self._switch.point_to(settings)
        logger = dependencies.get(LoggerProtocol)
        if logger is not None:
            self._logger = cast(LoggerProtocol, logger)
            if self._service is not None:
                self._service.attach_logger(self._logger.child("telemetry"))

    def provided(self) -> Mapping[type, object]:
        return {TelemetryProtocol: self.service}

    async def start(self) -> None:
        self.service.announce()
        self.service.begin_export()

    async def stop(self) -> None:
        await self.service.end_export()

    def health(self) -> Health:
        status = self.service.status()
        data = status.to_dict()
        if not status.enabled:
            return Health.ok("telemetry is switched off", **data)
        if status.last_error is not None:
            return Health.degraded(
                f"traces are not reaching the collector: {status.last_error}", **data
            )
        if status.dropped_series:
            return Health.degraded(
                f"{status.dropped_series} metric label sets were dropped at telemetry_max_series",
                **data,
            )
        return Health.ok(f"{status.series} series, {status.spans_recorded} spans", **data)
