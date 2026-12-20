"""Framework-independent ASGI pieces. Nothing here imports FastAPI or Starlette."""

from __future__ import annotations

import re
import time
import uuid
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

from arche.core import LogTarget
from arche.logging import log_context

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

#: Returns the logger to use, or None for "not available (yet)". Called for every request, so a
#: logger that is connected after start-up is picked up without re-creating the middleware.
LogProvider = Callable[[], LogTarget | None]

REQUEST_ID_HEADER = "x-request-id"
_SAFE_ID = re.compile(r"[A-Za-z0-9._\-]{1,128}")


def accept_request_id(value: str | None) -> str | None:
    """A client-supplied id if it is short and plain, else None. Never trust it blindly: the id
    ends up in logs and response headers."""
    return value if value is not None and _SAFE_ID.fullmatch(value) else None


class RequestContextMiddleware:
    """Gives every HTTP request an id, binds it to all log lines written while the request is
    handled (``log_context``), returns it in a response header, and writes one access-log line.

    Pure ASGI, so it works under FastAPI/Starlette or any other ASGI framework, and it does not
    buffer or alter bodies.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        log: LogProvider | None = None,
        header: str = REQUEST_ID_HEADER,
        access_log: bool = True,
        slow_seconds: float = 0.0,
        new_id: Callable[[], str] = lambda: uuid.uuid4().hex,
    ) -> None:
        self.app = app
        self._log = log
        self._header = header.lower().encode("latin-1")
        self._access_log = access_log
        self._slow = slow_seconds
        self._new_id = new_id

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":  # lifespan and websocket events pass straight through
            await self.app(scope, receive, send)
            return

        request_id = accept_request_id(self._incoming_id(scope)) or self._new_id()
        scope.setdefault("state", {})["request_id"] = request_id
        status = 0
        failure: Exception | None = None
        started = time.perf_counter()

        async def send_with_id(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                headers = [*message.get("headers", []), (self._header, request_id.encode())]
                message = {**message, "headers": headers}
            await send(message)

        with log_context(request_id=request_id):
            try:
                await self.app(scope, receive, send_with_id)
            except Exception as exc:
                failure = exc
                raise
            finally:
                self._record(scope, status, failure, time.perf_counter() - started)

    def _incoming_id(self, scope: Scope) -> str | None:
        for name, value in scope.get("headers", ()):
            if name == self._header:
                try:
                    return bytes(value).decode("ascii")
                except UnicodeDecodeError:
                    return None
        return None

    def _record(self, scope: Scope, status: int, failure: Exception | None, seconds: float) -> None:
        log = self._log() if self._log is not None else None
        if log is None:
            return
        fields: dict[str, object] = {
            "method": scope.get("method", ""),
            "path": scope.get("path", ""),
            "duration_ms": round(seconds * 1000, 2),
        }
        if failure is not None:
            log.error("request failed", status=500, exc_info=failure, **fields)
            return
        if self._access_log:
            level = log.warning if status >= 500 else log.info
            level("request", status=status, **fields)
        if self._slow > 0 and seconds > self._slow:
            log.warning("slow request", limit_seconds=self._slow, **fields)
