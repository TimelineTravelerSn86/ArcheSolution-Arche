"""Tracing: which work belonged to which request, across functions, threads and services.

A **trace** is the whole story of one request; a **span** is one step of it (the request itself,
the cell it ran, the call to Nix). Each has an id, a span knows its parent, and that is enough to
draw the story as a tree afterwards. The ids travel between services in the W3C ``traceparent``
header, so a caller's trace continues in ours.

    Proposition 12.4. Within a trace, every span's parent is a span of the same trace, and a
    child starts no earlier and ends no later than the span it was started inside of (it is
    entered and left inside it).
    Proposition 12.5. A span that is not sampled still carries the ids, so what is sent on
    to another service says the same thing the caller said; it is only not recorded.
    Proposition 12.6. Recording a span never raises and never waits for the network: a sink
    that is slow or broken loses spans (counted), not requests.

Spans are made with ``with telemetry.span("name"):`` (``async with`` works too). While one is
open its ids are on every log line written by that code (``log_context``), which is what lets a
log line be found from a trace and the other way round.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import re
import secrets
import time
from collections.abc import Awaitable, Callable, Mapping
from contextvars import ContextVar, Token
from types import TracebackType
from typing import Any, Protocol

from arche.logging import log_context
from arche.telemetry.models import SpanContext, SpanData

_TRACEPARENT = re.compile(
    r"(?P<version>[0-9a-f]{2})-(?P<trace>[0-9a-f]{32})-(?P<span>[0-9a-f]{16})"
    r"-(?P<flags>[0-9a-f]{2})(?P<rest>-.*)?\Z"
)
_ZERO_TRACE, _ZERO_SPAN = "0" * 32, "0" * 16

_current: ContextVar[Span | None] = ContextVar("arche_current_span", default=None)


def parse_traceparent(value: str | None) -> SpanContext | None:
    """The context in a ``traceparent`` header, or None when it is absent or malformed. Never
    raises: a client sends whatever it likes, and a bad header means "start a new trace"."""
    if not value:
        return None
    found = _TRACEPARENT.match(value.strip())
    if found is None or found["version"] == "ff":
        return None
    if found["version"] == "00" and found["rest"]:  # version 00 has exactly four fields
        return None
    if found["trace"] == _ZERO_TRACE or found["span"] == _ZERO_SPAN:
        return None
    return SpanContext(found["trace"], found["span"], bool(int(found["flags"], 16) & 1))


def new_trace_id() -> str:
    return secrets.token_hex(16)


def new_span_id() -> str:
    return secrets.token_hex(8)


class Span:
    """One step of a trace. Use it as a context manager; ``set`` adds facts, ``fail`` marks it."""

    def __init__(
        self,
        name: str,
        *,
        kind: str,
        context: SpanContext,
        parent_id: str | None,
        recording: bool,
        attributes: Mapping[str, Any],
        finish: Callable[[SpanData], None],
    ) -> None:
        self.name = name
        self.kind = kind
        self.context = context
        self.parent_id = parent_id
        self.recording = recording
        self.attributes: dict[str, Any] = {k: v for k, v in attributes.items() if v is not None}
        self.status = "unset"
        self.status_message = ""
        self._finish = finish
        self._start_ns = time.time_ns()
        self._started = time.perf_counter()
        self._token: Token[Span | None] | None = None
        self._log: contextlib.AbstractContextManager[None] | None = None
        self._ended = False

    def set(self, **attributes: object) -> None:
        if self.recording:
            self.attributes.update({k: v for k, v in attributes.items() if v is not None})

    def fail(self, error: BaseException | str) -> None:
        self.status = "error"
        if isinstance(error, BaseException):
            self.status_message = f"{type(error).__name__}: {error}"[:300]
            self.set(**{"exception.type": type(error).__name__})
        else:
            self.status_message = error[:300]

    def traceparent(self) -> str:
        return self.context.traceparent()

    def __enter__(self) -> Span:
        self._token = _current.set(self)
        self._log = log_context(trace_id=self.context.trace_id, span_id=self.context.span_id)
        self._log.__enter__()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if exc is not None:
            if isinstance(exc, asyncio.CancelledError):
                self.set(cancelled=True)  # not a failure of this step: someone stopped waiting
            else:
                self.fail(exc)
        if self._log is not None:
            self._log.__exit__(None, None, None)
            self._log = None
        if self._token is not None:
            with contextlib.suppress(ValueError):  # left in another context than it was entered
                _current.reset(self._token)
            self._token = None
        self.end()

    async def __aenter__(self) -> Span:
        return self.__enter__()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.__exit__(exc_type, exc, tb)

    def end(self) -> None:
        """Finish the span (leaving the ``with`` block does it). Safe to call twice."""
        if self._ended:
            return
        self._ended = True
        if not self.recording:
            return
        duration_ns = int((time.perf_counter() - self._started) * 1e9)
        self._finish(
            SpanData(
                name=self.name,
                kind=self.kind,
                trace_id=self.context.trace_id,
                span_id=self.context.span_id,
                parent_id=self.parent_id,
                start_ns=self._start_ns,
                end_ns=self._start_ns + duration_ns,
                attributes=dict(self.attributes),
                status=self.status,
                status_message=self.status_message,
            )
        )


class NullSpan:
    """What ``span()`` returns when telemetry is off: the same surface, nothing behind it."""

    recording = False
    name = ""
    context = SpanContext(_ZERO_TRACE, _ZERO_SPAN, False)
    status = "unset"

    def set(self, **attributes: object) -> None:
        return None

    def fail(self, error: BaseException | str) -> None:
        return None

    def traceparent(self) -> str:
        return self.context.traceparent()

    def end(self) -> None:
        return None

    def __enter__(self) -> NullSpan:
        return self

    def __exit__(self, *exc_info: object) -> None:
        return None

    async def __aenter__(self) -> NullSpan:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        return None


def current_span() -> Span | None:
    return _current.get()


# -- where finished spans go --------------------------------------------------------------
class SpanSink(Protocol):
    def emit(self, span: SpanData) -> None:
        """Take a finished span. Must not block and must not raise."""
        ...


def _attribute(key: str, value: object) -> dict[str, Any]:
    if isinstance(value, bool):
        body: dict[str, Any] = {"boolValue": value}
    elif isinstance(value, int):
        body = {"intValue": str(value)}  # OTLP/JSON writes 64-bit integers as strings
    elif isinstance(value, float):
        body = {"doubleValue": value}
    else:
        body = {"stringValue": str(value)}
    return {"key": key, "value": body}


_KINDS = {"internal": 1, "server": 2, "client": 3}


def otlp_payload(spans: list[SpanData], *, service: str, version: str) -> dict[str, Any]:
    """The body of an OTLP/HTTP JSON export request (``POST /v1/traces``).

    Ids are lower-case hex strings and times are nanoseconds since the epoch written as strings,
    which is how the OTLP JSON encoding differs from plain protobuf-JSON."""
    return {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [
                        _attribute("service.name", service),
                        _attribute("service.version", version),
                    ]
                },
                "scopeSpans": [
                    {
                        "scope": {"name": "arche.telemetry", "version": version},
                        "spans": [
                            {
                                "traceId": span.trace_id,
                                "spanId": span.span_id,
                                **({"parentSpanId": span.parent_id} if span.parent_id else {}),
                                "name": span.name,
                                "kind": _KINDS.get(span.kind, 1),
                                "startTimeUnixNano": str(span.start_ns),
                                "endTimeUnixNano": str(span.end_ns),
                                "attributes": [
                                    _attribute(key, value) for key, value in span.attributes.items()
                                ],
                                "status": (
                                    {"code": 2, "message": span.status_message}
                                    if span.status == "error"
                                    else {"code": 0}
                                ),
                            }
                            for span in spans
                        ],
                    }
                ],
            }
        ]
    }


Post = Callable[[str, dict[str, Any], dict[str, str]], Awaitable[None]]


def parse_headers(text: str) -> dict[str, str]:
    """``"a=1, b=2"`` -> ``{"a": "1", "b": "2"}``; what is not a pair is ignored."""
    pairs = (item.partition("=") for item in text.split(",") if "=" in item)
    return {name.strip(): value.strip() for name, _, value in pairs if name.strip()}


def traces_url(endpoint: str) -> str:
    base = endpoint.strip().rstrip("/")
    return base if base.endswith("/v1/traces") else f"{base}/v1/traces"


async def _default_post(url: str, body: dict[str, Any], headers: dict[str, str]) -> None:
    from arche.telemetry.adapters.httpx_otlp import post  # loaded only when something is sent

    await post(url, body, headers)


class OtlpExporter:
    """Collects finished spans and sends them in batches from a background task.

    ``emit`` only appends to a bounded queue (Proposition 12.6): when the collector is slow or
    gone the oldest spans are dropped, counted and reported, and requests are not affected."""

    def __init__(
        self,
        *,
        endpoint: Callable[[], str],
        headers: Callable[[], str],
        service: Callable[[], str],
        version: str,
        queue_size: Callable[[], int],
        interval: Callable[[], float],
        post: Post = _default_post,
        batch: int = 256,
    ) -> None:
        self._endpoint, self._headers, self._service = endpoint, headers, service
        self._version, self._queue_size, self._interval = version, queue_size, interval
        self._post = post
        self._batch = batch
        self._queue: collections.deque[SpanData] = collections.deque()
        self._task: asyncio.Task[None] | None = None
        self.exported = self.failures = self.dropped = 0
        self.last_error: str | None = None

    @property
    def configured(self) -> bool:
        return bool(self._endpoint())

    def emit(self, span: SpanData) -> None:
        if not self.configured:
            return
        if len(self._queue) >= self._queue_size():
            self._queue.popleft()
            self.dropped += 1
        self._queue.append(span)

    async def flush(self) -> None:
        """Send what is queued, in batches. A failed batch is dropped, not retried forever."""
        while self._queue and self.configured:
            batch = [self._queue.popleft() for _ in range(min(self._batch, len(self._queue)))]
            body = otlp_payload(batch, service=self._service(), version=self._version)
            try:
                await self._post(traces_url(self._endpoint()), body, parse_headers(self._headers()))
            except Exception as exc:
                self.failures += 1
                self.dropped += len(batch)
                self.last_error = f"{type(exc).__name__}: {exc}"[:300]
                return
            self.exported += len(batch)
            self.last_error = None

    def start(self) -> None:
        """Begin sending in the background. If a sender is already running (an application's
        lifecycle can be entered more than once, each time on a loop of its own, as a test
        client does), keep it; only one whose loop is gone is replaced."""
        task = self._task
        if task is not None and not task.done() and not task.get_loop().is_closed():
            return
        self._task = asyncio.get_running_loop().create_task(self._loop())

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(self._interval())
            await self.flush()

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            owner = task.get_loop()
            if owner is asyncio.get_running_loop():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            elif (
                not owner.is_closed()
            ):  # a task cannot be awaited from another loop: ask it to stop
                owner.call_soon_threadsafe(task.cancel)
        with contextlib.suppress(Exception, asyncio.TimeoutError):
            await asyncio.wait_for(self.flush(), timeout=5.0)
