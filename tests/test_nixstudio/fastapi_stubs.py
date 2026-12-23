"""Stand-ins for FastAPI and pydantic, shared by the route tests that cannot use the real ones.

``stubbed()`` swaps them into ``sys.modules`` and imports the routes against them, so each route
function can be called directly with a real engine behind it. Real FastAPI is exercised by the
``test_app_fastapi*.py`` files, which need the libraries installed.
"""

import contextlib
import importlib
import sys
import types

_NAMES = (
    "fastapi",
    "fastapi.responses",
    "fastapi.middleware",
    "fastapi.middleware.cors",
    "pydantic",
    "arche.hosts.fastapi",
    "nixstudio.app",
    "nixstudio.api.deps",
    "nixstudio.api.limits",
    "nixstudio.api.schemas",
    "nixstudio.api.handlers",
    "nixstudio.api.notebook_routes",
    "nixstudio.api.routes",
    "nixstudio.api.streaming",
    "nixstudio.api.closure_routes",
    "nixstudio.api.diff_routes",
    "nixstudio.api.auth_routes",
    "nixstudio.api.cors",
    "nixstudio.api.catalog_routes",
    "nixstudio.api.terminal_routes",
)


# -- stand-ins ----------------------------------------------------------------------------
class FieldInfo:
    def __init__(self, default=..., default_factory=None, **_rules):
        self.default, self.default_factory = default, default_factory


def Field(default=..., default_factory=None, **rules):
    return FieldInfo(default, default_factory, **rules)


class BaseModel:
    """Fills declared fields from keyword arguments or their defaults, like the real one."""

    def __init__(self, **values):
        for klass in reversed(type(self).__mro__):
            for name in getattr(klass, "__annotations__", {}):
                if name in values:
                    value = values[name]
                else:
                    default = getattr(type(self), name, ...)
                    if isinstance(default, FieldInfo):
                        factory = default.default_factory
                        default = factory() if factory else default.default
                    if default is ...:
                        raise TypeError(f"{name} is required")
                    value = default
                setattr(self, name, value)


class Depends:
    def __init__(self, dependency):
        self.dependency = dependency


class HTTPException(Exception):
    def __init__(self, status_code, detail=None, headers=None):
        super().__init__(detail)
        self.status_code, self.detail, self.headers = status_code, detail, headers


class Response:
    def __init__(self, content=None, status_code=200, headers=None, media_type=None):
        self.content, self.status_code, self.headers, self.media_type = (
            content,
            status_code,
            headers or {},
            media_type,
        )
        self.cookies, self.deleted_cookies = {}, []

    def set_cookie(self, key, value="", **options):
        self.cookies[key] = {"value": value, **options}

    def delete_cookie(self, key, **options):
        self.deleted_cookies.append({"key": key, **options})


class JSONResponse(Response):
    def __init__(self, content, status_code=200, headers=None):
        super().__init__(content, status_code, headers, "application/json")


class StreamingResponse(Response):
    """Keeps the async iterator it was given, so a test can read the body like a client."""

    def __init__(self, content, status_code=200, headers=None, media_type=None):
        super().__init__(content, status_code, headers, media_type)


def Query(*args, **options):
    return ("query", options)


class Request:
    def __init__(
        self,
        body=b"",
        headers=None,
        app=None,
        chunks=None,
        cookies=None,
        method="GET",
        scope=None,
        client=None,
    ):
        self.headers = headers or {}
        self.client = client  # an object with .host, like Starlette's
        self.app = app
        self.cookies = cookies or {}
        self.method = method
        self.scope = scope or {}
        self._chunks = chunks if chunks is not None else ([body] if body else [])

    async def stream(self):
        for chunk in self._chunks:
            yield chunk


class CORSMiddleware:
    """Only its name and the options it is given matter to the tests."""


class FakeRouter:
    def __init__(self, **options):
        self.options, self.routes = options, {}

    def _register(self, method):
        def decorator(path, **options):
            def register(function):
                self.routes[(method, path)] = (function, options)
                return function

            return register

        return decorator

    def __getattr__(self, method):
        if method in {"get", "post", "patch", "delete", "put"}:
            return self._register(method.upper())
        raise AttributeError(method)


class FakeApp:
    def __init__(self, lifespan=None, **options):
        self.lifespan, self.options = lifespan, options
        self.state = types.SimpleNamespace()
        self.routers, self.handlers, self.middleware = [], {}, []
        self.router_dependencies = []

    def add_middleware(self, cls, **options):
        self.middleware.append((cls, options))

    def include_router(self, router, prefix="", dependencies=None):
        self.routers.append((router, prefix))
        self.router_dependencies.append(dependencies)

    def add_exception_handler(self, kind, handler):
        self.handlers[kind] = handler


@contextlib.contextmanager
def stubbed():
    saved = {name: sys.modules.get(name) for name in _NAMES}
    fastapi = types.ModuleType("fastapi")
    fastapi.APIRouter, fastapi.Depends, fastapi.FastAPI = FakeRouter, Depends, FakeApp
    fastapi.HTTPException, fastapi.Query, fastapi.Request, fastapi.Response = (
        HTTPException,
        Query,
        Request,
        Response,
    )
    responses = types.ModuleType("fastapi.responses")
    responses.JSONResponse, responses.StreamingResponse = JSONResponse, StreamingResponse
    fastapi.responses = responses
    fastapi.__path__ = []
    middleware = types.ModuleType("fastapi.middleware")
    middleware.__path__ = []
    cors = types.ModuleType("fastapi.middleware.cors")
    cors.CORSMiddleware = CORSMiddleware
    middleware.cors = cors
    fastapi.middleware = middleware
    pydantic = types.ModuleType("pydantic")
    pydantic.BaseModel, pydantic.Field = BaseModel, Field
    sys.modules.update(
        {
            "fastapi": fastapi,
            "fastapi.responses": responses,
            "pydantic": pydantic,
            "fastapi.middleware": middleware,
            "fastapi.middleware.cors": cors,
        }
    )
    for name in _NAMES[5:]:
        sys.modules.pop(name, None)
    try:
        yield types.SimpleNamespace(
            routes=importlib.import_module("nixstudio.api.notebook_routes"),
            runner_routes=importlib.import_module("nixstudio.api.routes"),
            auth_routes=importlib.import_module("nixstudio.api.auth_routes"),
            deps=importlib.import_module("nixstudio.api.deps"),
            limits=importlib.import_module("nixstudio.api.limits"),
            cors=importlib.import_module("nixstudio.api.cors"),
            closure_routes=importlib.import_module("nixstudio.api.closure_routes"),
            diff_routes=importlib.import_module("nixstudio.api.diff_routes"),
            catalog_routes=importlib.import_module("nixstudio.api.catalog_routes"),
            terminal_routes=importlib.import_module("nixstudio.api.terminal_routes"),
            schemas=importlib.import_module("nixstudio.api.schemas"),
            handlers=importlib.import_module("nixstudio.api.handlers"),
            app=importlib.import_module("nixstudio.app"),
        )
    finally:
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module
