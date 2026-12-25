"""The module's port: provides sign-in; needs the database; may use settings, logs, notebooks
and the terminal (whose data it erases when an account goes)."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Mapping
from typing import cast

from arche.core import Connector, Health, ModuleSpec, SettingsSwitch
from arche.ext.database import DatabaseProtocol
from arche.logging.protocols import LoggerProtocol
from arche.telemetry import TelemetryProtocol
from nixstudio.auth._meta import NAME, VERSION
from nixstudio.auth.adapters.httpx_client import HttpxOAuthHttp
from nixstudio.auth.erasers import NotebooksEraser, TerminalEraser, WorkspaceEraser
from nixstudio.auth.migrations import MIGRATIONS, MODULE
from nixstudio.auth.properties import AuthConfig
from nixstudio.auth.protocols import (
    AccountStore,
    AuthProtocol,
    AuthSettings,
    OAuthHttp,
    OwnerEraser,
    ProviderFactory,
)
from nixstudio.auth.providers import builtin_providers
from nixstudio.auth.service import AuthService
from nixstudio.auth.store import SqliteAccountStore
from nixstudio.notebooks import NotebooksProtocol
from nixstudio.terminal import TerminalProtocol
from nixstudio.workspace import WorkspaceProtocol


class AuthApi(Connector):
    """Connection point of ``nixstudio.auth``.

    ``DatabaseProtocol`` is required: the engine starts the database first, so the account
    tables exist by the time this module starts. Notebooks and the terminal are optional;
    when present, deleting an account erases what they hold for it. ``providers`` replaces the
    built-in ways of signing in (Google, GitHub), ``http`` the client that finishes a sign-in,
    ``erasers`` adds data held elsewhere, ``store_factory`` replaces the sqlite storage and
    ``clock`` the time source (tests move it).
    """

    spec = ModuleSpec(
        name=NAME,
        version=VERSION,
        provides=(AuthProtocol,),
        requires=(DatabaseProtocol,),
        optional=(
            AuthSettings,
            LoggerProtocol,
            NotebooksProtocol,
            TerminalProtocol,
            WorkspaceProtocol,
            TelemetryProtocol,
        ),
        deferred=(
            NotebooksProtocol,
            TerminalProtocol,
            WorkspaceProtocol,
        ),  # used when an account is erased
    )
    sections = ((AuthConfig, AuthSettings),)

    def __init__(
        self,
        settings: AuthSettings | object | None = None,
        *,
        providers: Mapping[str, ProviderFactory] | None = None,
        http: OAuthHttp | None = None,
        erasers: Iterable[OwnerEraser] = (),
        store_factory: Callable[[DatabaseProtocol], AccountStore] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._explicit = settings is not None
        self._switch = SettingsSwitch(settings)
        self._providers = dict(providers) if providers is not None else builtin_providers()
        self._http = http
        self._extra_erasers = tuple(erasers)
        self._store_factory = store_factory or SqliteAccountStore
        self._clock = clock
        self._database: DatabaseProtocol | None = None
        self._logger: LoggerProtocol | None = None
        self._notebooks: NotebooksProtocol | None = None
        self._terminal: TerminalProtocol | None = None
        self._workspace: WorkspaceProtocol | None = None
        self._telemetry: TelemetryProtocol | None = None
        self._service: AuthService | None = None

    @property
    def service(self) -> AuthService:
        """Built on first use; building it touches no storage and makes no request."""
        if self._service is None:
            config = AuthConfig(self._switch)
            http = self._http or HttpxOAuthHttp(lambda: config.http_timeout)
            service = AuthService(
                config, self._providers, http=http, erasers=self._extra_erasers, clock=self._clock
            )
            if self._database is not None:
                service.use_storage(self._database, self._store_factory(self._database))
            if self._logger is not None:
                service.attach_logger(self._logger.child("auth"))
            if self._notebooks is not None:
                service.add_eraser(NotebooksEraser(self._notebooks))
            if self._terminal is not None:
                service.add_eraser(TerminalEraser(self._terminal))
            if self._workspace is not None:
                service.add_eraser(WorkspaceEraser(self._workspace))
            if self._telemetry is not None:
                service.use_telemetry(self._telemetry)
            self._service = service
        return self._service

    def connect(self, dependencies: Mapping[type, object]) -> None:
        if not self._explicit:
            settings = dependencies.get(AuthSettings)
            if settings is not None:
                self._switch.point_to(settings)
        database = dependencies.get(DatabaseProtocol)
        if database is not None and database is not self._database:
            self._database = cast(DatabaseProtocol, database)
            self._database.register_migrations(MODULE, MIGRATIONS)
            if self._service is not None:
                self._service.use_storage(self._database, self._store_factory(self._database))
        logger = dependencies.get(LoggerProtocol)
        if logger is not None:
            self._logger = cast(LoggerProtocol, logger)
            if self._service is not None:
                self._service.attach_logger(self._logger.child("auth"))
        notebooks = dependencies.get(NotebooksProtocol)
        if notebooks is not None:
            self._notebooks = cast(NotebooksProtocol, notebooks)
            if self._service is not None:
                self._service.add_eraser(NotebooksEraser(self._notebooks))
        telemetry = dependencies.get(TelemetryProtocol)
        if telemetry is not None:
            self._telemetry = cast(TelemetryProtocol, telemetry)
            if self._service is not None:
                self._service.use_telemetry(self._telemetry)
        workspace = dependencies.get(WorkspaceProtocol)
        if workspace is not None and self._workspace is None:
            self._workspace = cast(WorkspaceProtocol, workspace)
            if self._service is not None:
                self._service.add_eraser(WorkspaceEraser(self._workspace))
        terminal = dependencies.get(TerminalProtocol)
        if terminal is not None:
            self._terminal = cast(TerminalProtocol, terminal)
            if self._service is not None:
                self._service.add_eraser(TerminalEraser(self._terminal))

    def provided(self) -> Mapping[type, object]:
        return {AuthProtocol: self.service}

    async def start(self) -> None:
        """Clear out whatever ran out while the server was off."""
        try:
            await self.service.purge()
        except Exception as exc:
            if self._logger is not None:
                self._logger.child("auth").error("start-up clean-up failed", error=repr(exc))

    def health(self) -> Health:
        if self._database is None:
            return Health.down("the database is not connected")
        status = self.service.status()
        stats = self.service.stats()
        data: dict[str, object] = {
            "mode": status.mode,
            "providers": [provider.id for provider in status.providers],
            "demo": status.demo_enabled,
            "users": stats.users,
            "demo_users": stats.demo_users,
            "sessions": stats.sessions,
            "pending_logins": stats.pending_logins,
        }
        if status.mode == "required" and not status.providers and not status.demo_enabled:
            return Health.degraded(
                "nobody can sign in: configure Google or GitHub, or enable demo accounts", **data
            )
        return Health.ok("", **data)
