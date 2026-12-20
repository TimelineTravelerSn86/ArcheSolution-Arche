"""The module's port: provides the terminal; may use settings, logging and the runner."""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from arche.core import Connector, Health, ModuleSpec, SettingsSwitch
from arche.logging.protocols import LoggerProtocol
from nixstudio.runner import RunnerProtocol
from nixstudio.terminal._meta import NAME, VERSION
from nixstudio.terminal.commands import CommandRegistry
from nixstudio.terminal.properties import TerminalConfig
from nixstudio.terminal.protocols import TerminalProtocol, TerminalSettings
from nixstudio.terminal.service import TerminalService
from nixstudio.terminal.universe import Universe


class TerminalApi(Connector):
    """Connection point of ``nixstudio.terminal``.

    Everything is optional. The machine is simulated, so the terminal needs nothing to run;
    the runner is used only by ``nix eval``, ``nix-instantiate`` and ``nix repl``, and without
    it those say so. ``registry`` replaces the built-in commands and ``universe`` the simulated
    package set.
    """

    spec = ModuleSpec(
        name=NAME,
        version=VERSION,
        provides=(TerminalProtocol,),
        optional=(TerminalSettings, LoggerProtocol, RunnerProtocol),
        deferred=(RunnerProtocol,),  # used when a command evaluates Nix
    )
    sections = ((TerminalConfig, TerminalSettings),)

    def __init__(
        self,
        settings: TerminalSettings | object | None = None,
        *,
        universe: Universe | None = None,
        registry: CommandRegistry | None = None,
    ) -> None:
        self._explicit = settings is not None
        self._switch = SettingsSwitch(settings)
        self._universe = universe
        self._registry = registry
        self._logger: LoggerProtocol | None = None
        self._runner: RunnerProtocol | None = None
        self._service: TerminalService | None = None

    @property
    def service(self) -> TerminalService:
        """Built on first use; building it opens no session."""
        if self._service is None:
            service = TerminalService(
                TerminalConfig(self._switch),
                universe=self._universe,
                registry=self._registry,
                runner=self._runner,
            )
            if self._logger is not None:
                service.attach_logger(self._logger.child("terminal"))
            self._service = service
        return self._service

    def connect(self, dependencies: Mapping[type, object]) -> None:
        if not self._explicit:
            settings = dependencies.get(TerminalSettings)
            if settings is not None:
                self._switch.point_to(settings)
        logger = dependencies.get(LoggerProtocol)
        if logger is not None:
            self._logger = cast(LoggerProtocol, logger)
            if self._service is not None:
                self._service.attach_logger(self._logger.child("terminal"))
        runner = dependencies.get(RunnerProtocol)
        if runner is not None:
            self._runner = cast(RunnerProtocol, runner)
            if self._service is not None:
                self._service.use_runner(self._runner)

    def provided(self) -> Mapping[type, object]:
        return {TerminalProtocol: self.service}

    def health(self) -> Health:
        status = self.service.status()
        return Health.ok(
            sessions=status.sessions,
            commands=status.commands,
            packages=status.packages,
            eval=status.eval_available,
        )
