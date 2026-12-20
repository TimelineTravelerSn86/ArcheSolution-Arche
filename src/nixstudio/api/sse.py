"""Server-sent events, without any web framework: frame events, keep the connection alive,
report errors, and make sure the producer is stopped when the client goes away.

A frame is ``id: n``, ``event: <name>``, ``data: <one line of JSON>`` and a blank line, which
is what ``EventSource`` and every SSE parser expects. A comment line (``: keep-alive``) is
sent when nothing happened for a while, so proxies do not close an idle connection.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from typing import Any, Protocol

from nixstudio.api.errors import HANDLED, http_error_for

HEARTBEAT = 15.0  # seconds of silence before a keep-alive comment


class StreamEvent(Protocol):
    """Anything with a ``name`` and a ``to_dict()``: the runner's and notebooks' events."""

    @property
    def name(self) -> str: ...

    def to_dict(self) -> dict[str, Any]: ...


def frame(number: int, name: str, data: dict[str, Any]) -> str:
    """One event as text. JSON escapes newlines inside strings, so ``data`` is always one line."""
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f"id: {number}\nevent: {name}\ndata: {payload}\n\n"


async def primed[T](source: AsyncIterator[T]) -> AsyncIterator[T]:
    """Wait for the first item, so a refusal (busy, disabled, not found...) is raised *now*, while
    the caller can still answer with a proper HTTP status. Once a streaming response has
    started, its status can no longer change.

    Closing the returned iterator closes ``source`` too, which is what stops a run."""
    iterator = source.__aiter__()
    try:
        first = await iterator.__anext__()
    except StopAsyncIteration:
        return _empty()

    async def rest() -> AsyncIterator[T]:
        try:
            yield first
            async for item in iterator:
                yield item
        finally:
            await _close(iterator)

    return rest()


async def _empty() -> AsyncIterator[Any]:
    return
    yield  # makes this an async generator


async def sse(
    source: AsyncIterator[StreamEvent], *, heartbeat: float = HEARTBEAT
) -> AsyncIterator[str]:
    """``source``'s events as SSE text, until it ends.

    A domain error mid-stream (a run was refused after it began, say) becomes an ``error`` event
    and a clean end. An unexpected error becomes a generic ``error`` event and is raised again,
    so the server logs it. Cancelling this (the client left) cancels ``source``."""
    iterator = source.__aiter__()
    pending: asyncio.Future[StreamEvent] | None = None
    number = 0
    try:
        while True:
            if pending is None:
                pending = asyncio.ensure_future(iterator.__anext__())
            if heartbeat > 0:
                done, _ = await asyncio.wait({pending}, timeout=heartbeat)
                if not done:
                    yield ": keep-alive\n\n"
                    continue
            try:
                event = await pending
            except StopAsyncIteration:
                return
            except Exception as error:
                pending = None
                number += 1
                known = isinstance(error, HANDLED)
                status, detail, _ = http_error_for(error) if known else (500, "internal error", {})
                yield frame(number, "error", {"status": status, "detail": detail})
                if not known:
                    raise
                return
            pending = None
            number += 1
            yield frame(number, event.name, event.to_dict())
    finally:
        if pending is not None and not pending.done():
            pending.cancel()
            await asyncio.wait({pending})
        if pending is not None and pending.done() and not pending.cancelled():
            pending.exception()  # mark retrieved
        await _close(iterator)


async def _close(iterator: object) -> None:
    close = getattr(iterator, "aclose", None)
    if close is not None:
        with contextlib.suppress(RuntimeError):  # "already running" if a cancelled step lingers
            await close()
