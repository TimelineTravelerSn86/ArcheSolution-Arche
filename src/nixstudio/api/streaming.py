"""The one place a framework response is made from a stream of events."""

from __future__ import annotations

from collections.abc import AsyncIterator

from fastapi.responses import StreamingResponse

from nixstudio.api.openapi import Responses
from nixstudio.api.sse import StreamEvent, sse

#: Documented on every streaming route (OpenAPI has no vocabulary for event streams).
EVENT_STREAM_RESPONSE: Responses = {
    200: {
        "description": "A stream of server-sent events: started, output, finished (and, for a "
        "whole notebook, skipped and done). An `error` event ends a stream that failed after "
        "it began. Close the connection to cancel the run.",
        "content": {"text/event-stream": {}},
    }
}


def event_stream(events: AsyncIterator[StreamEvent]) -> StreamingResponse:
    return StreamingResponse(
        sse(events),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
