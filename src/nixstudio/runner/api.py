"""The module's port: provides a runner; receives settings, logging and the pool (optional)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from arche.core import Connector, Health, ModuleSpec, SettingsSwitch
from arche.logging.protocols import LoggerProtocol
from arche.pool.protocols import PoolProtocol
from arche.telemetry import TelemetryProtocol
from nixstudio.runner._meta import NAME, VERSION
from nixstudio.runner.properties import RunnerConfig
from nixstudio.runner.protocols import Runner, RunnerProtocol, RunnerSettings
from nixstudio.runner.service import SIMULATED, SUBPROCESS, RunnerService
from nixstudio.runner.simulated import Scripts, SimulatedRunner
from nixstudio.runner.subprocess_runner import SubprocessRunner
from nixstudio.workspace.protocols import WorkspaceProtocol


class RunnerApi(Connector):
    """Connection point of ``nixstudio.runner``.

    ``adapters`` replaces the built-in ones (``{"simulated": ..., "subprocess": ...}``): handy
    for tests and for a future Jupyter-kernel adapter. ``scripts`` teaches the built-in simulated
    runner more prepared answers (``{(kind, normalised code): (stdout, stderr, exit code)}``)
    without replacing it: the catalog uses this so its examples work with no Nix installed.
    """

    spec = ModuleSpec(
        name=NAME,
        version=VERSION,
        provides=(RunnerProtocol,),
        optional=(
            RunnerSettings,
            LoggerProtocol,
            PoolProtocol,
            TelemetryProtocol,
            WorkspaceProtocol,
        ),
        deferred=(PoolProtocol,),  # used when a cell runs, not while starting
    )
    sections = ((RunnerConfig, RunnerSettings),)

    def __init__(
        self,
        settings: RunnerSettings | object | None = None,
        *,
        adapters: Mapping[str, Runner] | None = None,
        scripts: Scripts | None = None,
    ) -> None:
        self._explicit = settings is not None
        self._switch = SettingsSwitch(settings)
        self._adapters = dict(adapters) if adapters else None
        self._scripts = scripts
        self._logger: LoggerProtocol | None = None
        self._pool: PoolProtocol | None = None
        self._telemetry: TelemetryProtocol | None = None
        self._service: RunnerService | None = None
        self._workspace: WorkspaceProtocol | None = None

    @property
    def service(self) -> RunnerService:
        """Built on first use; building it starts nothing."""
        if self._service is None:
            config = RunnerConfig(self._switch)
            adapters = self._adapters or {
                SIMULATED: SimulatedRunner(self._scripts),
                SUBPROCESS: SubprocessRunner(config),
            }
            service = RunnerService(config, adapters, pool=self._pool)
            if self._logger is not None:
                service.attach_logger(self._logger.child("runner"))
            if self._telemetry is not None:
                service.use_telemetry(self._telemetry)
            service.workspace = self._workspace
            self._service = service
        return self._service

    def connect(self, dependencies: Mapping[type, object]) -> None:
        if not self._explicit:
            settings = dependencies.get(RunnerSettings)
            if settings is not None:
                self._switch.point_to(settings)
        self._workspace = dependencies.get(WorkspaceProtocol)
        logger = dependencies.get(LoggerProtocol)
        if logger is not None:
            self._logger = cast(LoggerProtocol, logger)
            if self._service is not None:
                self._service.attach_logger(self._logger.child("runner"))
        pool = dependencies.get(PoolProtocol)
        if pool is not None:
            self._pool = cast(PoolProtocol, pool)
            if self._service is not None:
                self._service.use_pool(self._pool)
        telemetry = dependencies.get(TelemetryProtocol)
        if telemetry is not None:
            self._telemetry = cast(TelemetryProtocol, telemetry)
            if self._service is not None:
                self._service.use_telemetry(self._telemetry)

    def provided(self) -> Mapping[type, object]:
        return {RunnerProtocol: self.service}

    async def start(self) -> None:
        self.service.announce()

    def health(self) -> Health:
        status = self.service.status()
        data = status.to_dict()
        if status.mode == "subprocess" and not status.nix_available:
            return Health.down(
                "runner_mode is subprocess but nix-instantiate was not found", **data
            )
        if status.mode == "auto" and not status.nix_available:
            return Health.degraded("nix-instantiate not found: cells run in simulated mode", **data)
        return Health.ok(f"{status.active} running, {status.waiting} waiting", **data)

    def offers(self) -> tuple[type, ...]:
        return self.spec.provides
