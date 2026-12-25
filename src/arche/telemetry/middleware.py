"""The HTTP side of telemetry: one pure-ASGI middleware, so nothing here imports a framework.

For every request it
* continues the caller's trace (``traceparent``) or starts one, and runs the request inside a
  server span, so everything the request does can be seen as children of it;
* counts the request and its duration by method, *route template* (``/notebooks/{id}``, never the
  raw path: that would make a label out of whatever a client sends) and status;
* answers the metrics path itself, with an optional bearer token;
* returns the trace's ``traceparent`` in the response, so a client can quote it in a bug report.

    Proposition 12.7. The labels of the request metrics come from a fixed vocabulary (the
    HTTP methods, the route templates the application declared, the status codes), so a client
    cannot create series by choosing URLs.
"""

from __future__ import annotations

import hmac
import time
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

from arche.telemetry.protocols import TelemetryProtocol

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})
#: Slower than the defaults: a cell can take seconds.
REQUEST_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0)
CONTENT_TYPE = b"text/plain; version=0.0.4; charset=utf-8"


def route_template(scope: Scope) -> str:
    """The path as the application declared it, with the place it is mounted at in front (a
    sub-application mounted at ``/api`` declares ``/runner``; the client called ``/api/runner``),
    or ``unmatched``. FastAPI/Starlette put the matched route in the scope while routing, so
    this is read after the request was handled."""
    # newer FastAPI leaves an included router's prefix out of "route" and records it here
    context = scope.get("fastapi", {}).get("effective_route_context")
    route = context or scope.get("route")
    template = getattr(route, "path_format", None) or getattr(route, "path", None)
    if not template:
        return "unmatched"
    return f"{scope.get('root_path') or ''}{template}"


def _header(scope: Scope, name: bytes) -> str | None:
    for key, value in scope.get("headers", ()):
        if key == name:
            try:
                return bytes(value).decode("latin-1")
            except UnicodeDecodeError:
                return None
    return None


class TelemetryMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        *,
        telemetry: Callable[[], TelemetryProtocol | None],
        path: Callable[[], str] = lambda: "/metrics",
        token: Callable[[], str] = lambda: "",
        enabled: Callable[[], bool] = lambda: True,
    ) -> None:
        self.app = app
        self._telemetry = telemetry
        self._path, self._token, self._enabled = path, token, enabled
        self._instruments: tuple[Any, Any, Any] | None = None

    def _declare(self, telemetry: TelemetryProtocol) -> tuple[Any, Any, Any]:
        if self._instruments is None:
            self._instruments = (
                telemetry.counter(
                    "arche_http_requests_total",
                    "HTTP requests handled, by method, route template and status.",
                    ("method", "route", "status"),
                ),
                telemetry.histogram(
                    "arche_http_request_duration_seconds",
                    "Time to handle an HTTP request, by method and route template.",
                    ("method", "route"),
                    REQUEST_BUCKETS,
                ),
                telemetry.gauge(
                    "arche_http_requests_in_flight", "HTTP requests being handled now."
                ),
            )
        return self._instruments

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        telemetry = self._telemetry()
        if scope["type"] != "http" or telemetry is None or not self._enabled():
            await self.app(scope, receive, send)
            return
        path = self._path()
        if path and scope.get("path") == path and scope.get("method") in ("GET", "HEAD"):
            await self._serve_metrics(telemetry, scope, send)
            return
        await self._traced(telemetry, scope, receive, send)

    async def _serve_metrics(self, telemetry: TelemetryProtocol, scope: Scope, send: Send) -> None:
        wanted = self._token()
        if wanted:
            given = (_header(scope, b"authorization") or "").removeprefix("Bearer ").strip()
            if not hmac.compare_digest(given.encode(), wanted.encode()):
                await self._reply(send, 401, b"metrics need a bearer token\n", scope, bearer=True)
                return
        body = (await telemetry.scrape()).encode()
        await self._reply(send, 200, body, scope)

    @staticmethod
    async def _reply(
        send: Send, status: int, body: bytes, scope: Scope, *, bearer: bool = False
    ) -> None:
        headers = [(b"content-type", CONTENT_TYPE), (b"content-length", str(len(body)).encode())]
        if bearer:
            headers.append((b"www-authenticate", b"Bearer"))
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send(
            {"type": "http.response.body", "body": b"" if scope.get("method") == "HEAD" else body}
        )

    async def _traced(
        self, telemetry: TelemetryProtocol, scope: Scope, receive: Receive, send: Send
    ) -> None:
        requests, durations, in_flight = self._declare(telemetry)
        method = scope.get("method", "")
        method = method if method in METHODS else "OTHER"
        parent = telemetry.continue_trace(_header(scope, b"traceparent"))
        status = 500
        started = time.perf_counter()
        in_flight.inc()
        span = telemetry.span(
            f"{method} (routing)", kind="server", parent=parent, **{"http.method": method}
        )
        try:
            with span:
                traceparent = span.traceparent().encode()

                async def send_with_trace(message: Message) -> None:
                    nonlocal status
                    if message["type"] == "http.response.start":
                        status = message["status"]
                        headers = [*message.get("headers", []), (b"traceparent", traceparent)]
                        message = {**message, "headers": headers}
                    await send(message)

                try:
                    await self.app(scope, receive, send_with_trace)
                finally:
                    route = route_template(scope)
                    span.name = f"{method} {route}"
                    span.set(
                        **{
                            "http.route": route,
                            "http.status_code": status,
                            "request.id": scope.get("state", {}).get("request_id"),
                        }
                    )
                    if status >= 500:
                        span.fail(f"HTTP {status}")
        finally:
            in_flight.dec()
            route = route_template(scope)
            requests.inc(method=method, route=route, status=str(status))
            durations.observe(time.perf_counter() - started, method=method, route=route)
