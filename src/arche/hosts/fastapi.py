"""FastAPI host adapter: plug an Engine into a FastAPI app.

Needs FastAPI (``uv sync`` installs it through the ``api`` extra). The framework-free parts it
builds on live in ``arche.hosts.asgi`` and ``arche.hosts.health``::

    engine = build_engine()
    app = create_app(engine, title="My API")      # lifespan, request ids, /health, app.state.arche

    @app.get("/hits")
    async def hits(redis: Annotated[RedisProtocol, Provide(RedisProtocol)]): ...
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import JSONResponse

from arche.core import LogTarget
from arche.engine import Engine
from arche.hosts.asgi import REQUEST_ID_HEADER, RequestContextMiddleware
from arche.hosts.health import health_payload
from arche.logging.protocols import LoggerProtocol


def _engine_of(request: Request) -> Engine:
    engine = getattr(request.app.state, "arche", None)
    if engine is None:
        raise RuntimeError(
            "no engine on app.state.arche: build the app with arche.hosts.fastapi.create_app() "
            "or call install(app, engine)"
        )
    return engine  # type: ignore[no-any-return]


def Provide[T](protocol: type[T], name: str | None = None) -> T:
    """A FastAPI dependency that gives a handler the engine's service for ``protocol``.

    Use it in ``Annotated[...]`` (``runner: Annotated[Runner, Provide(Runner)]``). That is
    FastAPI's current style and, unlike ``= Provide(...)`` defaults, does not trip ruff's B008.

    ``name`` picks one extension's service when several provide it. The lookup happens on every
    request, so ``engine.override(...)`` works in tests exactly like FastAPI's own
    ``dependency_overrides``.
    """

    def resolve(request: Request) -> Any:
        return _engine_of(request).get(protocol, name)

    return Depends(resolve)  # type: ignore[no-any-return]


def get_engine(request: Request) -> Engine:
    """For handlers that need the engine itself, as ``Annotated[Engine, Depends(get_engine)]``."""
    return _engine_of(request)


def _http_logger(engine: Engine) -> Callable[[], LogTarget | None]:
    """``arche.http``, found lazily (the logging extension may be connected after install)."""
    cached: LogTarget | None = None

    def provide() -> LogTarget | None:
        nonlocal cached
        if cached is None:
            child = getattr(engine.get_optional(LoggerProtocol), "child", None)
            if callable(child):
                cached = child("http")
        return cached

    return provide


def _health_router(engine: Engine, path: str) -> APIRouter:
    router = APIRouter(tags=["ops"])

    @router.get(path)
    async def health() -> JSONResponse:
        """Readiness: the engine's state and every extension's health (503 when down)."""
        code, body = health_payload(await engine.health())
        return JSONResponse(body, status_code=code)

    @router.get(f"{path.rstrip('/')}/live")
    async def live() -> dict[str, str]:
        """Liveness: the process is up and answering."""
        return {"status": "ok"}

    return router


def install(
    app: FastAPI,
    engine: Engine,
    *,
    health_path: str = "/health",
    header: str = REQUEST_ID_HEADER,
    access_log: bool = True,
    slow_request_seconds: float = 0.0,
) -> FastAPI:
    """Attach ``engine`` to an existing app: ``app.state.arche``, request-id and access-log
    middleware, and the health routes. Wires the engine now (not at start-up) so configuration
    mistakes fail when the app is created. Pass ``lifespan=engine.lifespan`` to ``FastAPI(...)``
    yourself, or use ``create_app``."""
    engine.wire()
    app.state.arche = engine
    app.add_middleware(
        RequestContextMiddleware,
        log=_http_logger(engine),
        header=header,
        access_log=access_log,
        slow_seconds=slow_request_seconds,
    )
    app.include_router(_health_router(engine, health_path))
    return app


def create_app(
    engine: Engine,
    *,
    health_path: str = "/health",
    header: str = REQUEST_ID_HEADER,
    access_log: bool = True,
    slow_request_seconds: float = 0.0,
    **fastapi_options: Any,
) -> FastAPI:
    """A FastAPI app whose lifespan starts and stops ``engine``. Extra keyword arguments go to
    ``FastAPI(...)`` (``title=``, ``version=``, ...)."""
    app = FastAPI(lifespan=engine.lifespan, **fastapi_options)
    return install(
        app,
        engine,
        health_path=health_path,
        header=header,
        access_log=access_log,
        slow_request_seconds=slow_request_seconds,
    )
