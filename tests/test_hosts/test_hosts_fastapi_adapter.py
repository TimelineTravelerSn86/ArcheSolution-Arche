"""The FastAPI adapter, tested against a stand-in for the handful of FastAPI classes it uses.

This checks OUR logic (what we register, resolve and return). That FastAPI itself accepts it
is checked by tests/test_nixstudio/test_app_fastapi.py, which uses the real library.
"""

import asyncio
import contextlib
import importlib
import sys
import types

import pytest

from arche.core import Connector, ModuleSpec, Status
from arche.engine import Engine, EngineState
from arche.hosts.asgi import RequestContextMiddleware
from arche.logging import LogApi, LoggerProtocol


class Depends:
    def __init__(self, dependency):
        self.dependency = dependency


class JSONResponse:
    def __init__(self, content, status_code=200):
        self.content, self.status_code = content, status_code


class FakeRouter:
    def __init__(self, **options):
        self.options, self.routes = options, {}

    def get(self, path, **options):
        def register(function):
            self.routes[path] = function
            return function

        return register


class FakeApp:
    def __init__(self, lifespan=None, **options):
        self.lifespan, self.options = lifespan, options
        self.state = types.SimpleNamespace()
        self.middleware, self.routers = [], []

    def add_middleware(self, cls, **options):
        self.middleware.append((cls, options))

    def include_router(self, router):
        self.routers.append(router)


class Request:
    def __init__(self, app):
        self.app = app


@contextlib.contextmanager
def fake_fastapi():
    """Import arche.hosts.fastapi against stand-ins, then put sys.modules back exactly as it was."""
    names = ("fastapi", "fastapi.responses", "arche.hosts.fastapi")
    saved = {name: sys.modules.get(name) for name in names}
    package = types.ModuleType("fastapi")
    package.APIRouter, package.Depends, package.FastAPI, package.Request = (
        FakeRouter,
        Depends,
        FakeApp,
        Request,
    )
    responses = types.ModuleType("fastapi.responses")
    responses.JSONResponse = JSONResponse
    package.responses = responses
    sys.modules.update({"fastapi": package, "fastapi.responses": responses})
    sys.modules.pop("arche.hosts.fastapi", None)
    try:
        yield importlib.import_module("arche.hosts.fastapi")
    finally:
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module
        import arche.hosts

        if hasattr(arche.hosts, "fastapi"):
            del arche.hosts.fastapi


class Greeter: ...


class Service(Connector):
    spec = ModuleSpec("svc", "1", (Greeter,))

    def __init__(self, instance=None):
        self.instance = instance or Greeter()

    def provided(self):
        return {Greeter: self.instance}

    def connect(self, dependencies):
        pass


def engine_with(*extensions):
    engine = Engine(log_protocol=LoggerProtocol)
    for extension in extensions:
        engine.use(extension)
    return engine


# -- Provide ----------------------------------------------------------------------------
def test_provide_resolves_the_service_from_the_engine_on_the_app_at_request_time():
    with fake_fastapi() as adapter:
        service = Service()
        engine = engine_with(service)
        app = adapter.create_app(engine)
        marker = adapter.Provide(Greeter)
        assert isinstance(marker, Depends)
        assert marker.dependency(Request(app)) is service.instance


def test_provide_follows_overrides_so_tests_can_swap_a_service():
    with fake_fastapi() as adapter:
        app = adapter.create_app(engine_with(Service()))
        dependency = adapter.Provide(Greeter).dependency
        fake = Greeter()
        with app.state.arche.override(Greeter, fake):
            assert dependency(Request(app)) is fake
        assert dependency(Request(app)) is not fake


def test_provide_can_pick_between_two_providers_by_name():
    with fake_fastapi() as adapter:
        first, second = Service(), Service()
        engine = engine_with()
        engine.use(first, name="a").use(second, name="b")
        app = adapter.create_app(engine)
        assert adapter.Provide(Greeter, "b").dependency(Request(app)) is second.instance
        with pytest.raises(Exception, match="choose one"):
            adapter.Provide(Greeter).dependency(Request(app))


def test_a_request_to_an_app_without_an_engine_gets_a_helpful_error():
    with fake_fastapi() as adapter:
        bare = FakeApp()
        with pytest.raises(RuntimeError, match="create_app"):
            adapter.Provide(Greeter).dependency(Request(bare))
        with pytest.raises(RuntimeError, match="app.state.arche"):
            adapter.get_engine(Request(bare))


def test_get_engine_returns_the_engine_itself():
    with fake_fastapi() as adapter:
        engine = engine_with(Service())
        assert adapter.get_engine(Request(adapter.create_app(engine))) is engine


# -- install / create_app ---------------------------------------------------------------
def test_install_wires_the_engine_attaches_it_and_registers_middleware_and_routes():
    with fake_fastapi() as adapter:
        engine = engine_with(Service())
        app = FakeApp()
        assert (
            adapter.install(app, engine, access_log=False, slow_request_seconds=2.0, header="x-rid")
            is app
        )
        assert engine.state is EngineState.WIRED and app.state.arche is engine
        ((cls, options),) = app.middleware
        assert cls is RequestContextMiddleware
        assert (options["access_log"], options["slow_seconds"], options["header"]) == (
            False,
            2.0,
            "x-rid",
        )
        (router,) = app.routers
        assert set(router.routes) == {"/health", "/health/live"} and router.options == {
            "tags": ["ops"]
        }


def test_the_health_path_is_configurable_and_a_trailing_slash_is_handled():
    with fake_fastapi() as adapter:
        app = adapter.create_app(engine_with(Service()), health_path="/ops/health/")
        assert set(app.routers[0].routes) == {"/ops/health/", "/ops/health/live"}


def test_create_app_hands_the_engines_lifespan_and_fastapi_options_to_fastapi():
    with fake_fastapi() as adapter:
        engine = engine_with(Service())
        app = adapter.create_app(engine, title="Nix Studio", version="9")
        assert app.lifespan == engine.lifespan and app.options == {
            "title": "Nix Studio",
            "version": "9",
        }


def test_the_health_route_answers_503_until_the_engine_runs_then_200():
    with fake_fastapi() as adapter:
        engine = engine_with(Service())
        app = adapter.create_app(engine)
        health = app.routers[0].routes["/health"]
        before = asyncio.run(health())
        assert before.status_code == 503 and before.content["status"] == "down"

        async def during():
            async with engine:
                return await health()

        running = asyncio.run(during())
        assert running.status_code == 200 and running.content["status"] == str(Status.OK)
        assert set(running.content["components"]) == {"svc"}
        live = app.routers[0].routes["/health/live"]
        assert asyncio.run(live()) == {"status": "ok"}


def test_the_access_logger_is_found_lazily_cached_and_named_http():
    with fake_fastapi() as adapter:
        engine = engine_with(LogApi())
        app = adapter.create_app(engine)
        provide = app.middleware[0][1]["log"]
        first = provide()
        assert first.name == "arche.http" and provide() is first  # built once


def test_without_a_logging_extension_the_access_logger_is_simply_absent():
    with fake_fastapi() as adapter:
        app = adapter.create_app(engine_with(Service()))
        assert app.middleware[0][1]["log"]() is None


def test_the_module_leaves_no_trace_in_sys_modules():
    before = {name: sys.modules.get(name) for name in ("fastapi", "arche.hosts.fastapi")}
    with fake_fastapi():
        assert sys.modules["fastapi"] is not before["fastapi"]
    assert {name: sys.modules.get(name) for name in before} == before
