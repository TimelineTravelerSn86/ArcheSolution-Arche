"""Application composition: what Nix Studio is made of, and the ASGI app.

Run it with ``uvicorn nixstudio.app:create_app --factory``.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI

from arche.engine import Engine
from arche.engine.presets import standard
from arche.ext.database import DatabaseApi
from arche.hosts.fastapi import create_app as create_host_app
from arche.limits import LimitsApi
from arche.settings import SettingsApi
from arche.telemetry import TelemetryApi
from nixstudio._meta import VERSION
from nixstudio.api.auth_routes import router as auth_router
from nixstudio.api.catalog_routes import router as catalog_router
from nixstudio.api.closure_routes import router as closure_router
from nixstudio.api.cors import install_cors
from nixstudio.api.deps import authenticated
from nixstudio.api.diff_routes import router as diff_router
from nixstudio.api.handlers import install_error_handlers
from nixstudio.api.limits import RULES
from nixstudio.api.notebook_routes import router as notebook_router
from nixstudio.api.routes import router
from nixstudio.api.terminal_routes import router as terminal_router
from nixstudio.api.workspace_routes import router as workspace_router
from nixstudio.auth import AuthApi, AuthProtocol
from nixstudio.catalog import CatalogApi, curated_scripts
from nixstudio.closure import ClosureApi
from nixstudio.diff import DiffApi
from nixstudio.nix import NixApi
from nixstudio.notebooks import NotebooksApi
from nixstudio.runner import RunnerApi
from nixstudio.scope import ScopeApi
from nixstudio.terminal import TerminalApi
from nixstudio.workspace import WorkspaceApi

#: Every route lives under this path. Sign-in providers are told to return to
#: ``<auth_public_url>/api/auth/callback/<provider>`` (see ``nixstudio.auth.CALLBACK_PATH``).
API_PREFIX = "/api"


def build_engine(
    settings: SettingsApi | None = None,
    *,
    runner: RunnerApi | None = None,
    database: DatabaseApi | None = None,
    notebooks: NotebooksApi | None = None,
    scope: ScopeApi | None = None,
    nix: NixApi | None = None,
    closure: ClosureApi | None = None,
    diff: DiffApi | None = None,
    catalog: CatalogApi | None = None,
    terminal: TerminalApi | None = None,
    workspace: WorkspaceApi | None = None,
    auth: AuthApi | None = None,
    limits: LimitsApi | None = None,
    telemetry: TelemetryApi | None = None,
    **engine_options: Any,
) -> Engine:
    """Settings, logging, the pool, and Nix Studio's own extensions, in a working order.

    This is the one place that says what the system is made of: add an extension here. The
    order below does not matter (the engine works it out from what each one needs), but
    reading it top to bottom tells the story: storage, running, then what uses both.
    """
    engine = standard(settings=settings, **engine_options)
    engine.use(database or DatabaseApi())
    engine.use(limits or LimitsApi(rules=RULES))  # who may ask how often
    engine.use(telemetry or TelemetryApi())  # what it is doing: metrics and traces
    # the catalog teaches the simulated runner its examples, so they answer with no Nix installed
    engine.use(runner or RunnerApi(scripts=curated_scripts()))
    engine.use(scope or ScopeApi())  # what a Nix cell can see: cells above, locked nixpkgs
    engine.use(notebooks or NotebooksApi())
    engine.use(nix or NixApi())
    engine.use(closure or ClosureApi())
    engine.use(diff or DiffApi())
    engine.use(catalog or CatalogApi())
    engine.use(terminal or TerminalApi())
    engine.use(workspace or WorkspaceApi())
    engine.use(auth or AuthApi())  # who is asking; erases notebooks and terminals with an account
    return engine


def create_app(engine: Engine | None = None) -> FastAPI:
    """The FastAPI app. Its lifespan starts and stops the engine; routes get services from it."""
    app = create_host_app(
        engine or build_engine(),
        title="Nix Studio",
        version=VERSION,
        description="An interactive workbench for learning Nix, NixOS and flakes.",
    )
    install_error_handlers(app)
    auth = app.state.arche.get_optional(AuthProtocol)
    if auth is not None:  # the browser app may live on another origin and send its cookie
        install_cors(app, auth.origins())
    app.include_router(auth_router, prefix=API_PREFIX)  # public: a person has no session yet
    # everything else needs one (in open mode, nobody has to sign in: see ``auth_mode``)
    for protected in (
        router,
        notebook_router,
        closure_router,
        diff_router,
        catalog_router,
        terminal_router,
    ):
        app.include_router(protected, prefix=API_PREFIX, dependencies=[authenticated])
    app.include_router(workspace_router, prefix=API_PREFIX)  # guards itself: ticket, then socket
    return app
