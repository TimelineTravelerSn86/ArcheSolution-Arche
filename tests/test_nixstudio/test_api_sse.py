"""Server-sent events without a web framework: framing, keep-alive, errors, cancellation."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from nixstudio.api.sse import frame, primed, sse
from nixstudio.notebooks import NotebookNotFoundError
from nixstudio.runner import RunnerBusyError


def aio(test):
    def wrapper():
        return asyncio.run(test())

    wrapper.__name__, wrapper.__doc__ = test.__name__, test.__doc__
    return wrapper


def event(name, **data):
    return SimpleNamespace(name=name, to_dict=lambda: data)


async def collect(frames):
    return [item async for item in frames]


def data_of(text):
    (line,) = [ln for ln in text.splitlines() if ln.startswith("data: ")]
    return json.loads(line[len("data: ") :])


class Source:
    """An async iterator over scripted items (events or exceptions) that records being closed."""

    def __init__(self, *items, gate=None):
        self.items, self.gate, self.closed, self.cancelled = list(items), gate, False, False

    def __aiter__(self):
        return self._run()

    async def _run(self):
        try:
            for item in self.items:
                if item == "WAIT":
                    await self.gate.wait()
                    continue
                if isinstance(item, BaseException):
                    raise item
                yield item
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        finally:
            self.closed = True


# -- framing ------------------------------------------------------------------------------
def test_a_frame_is_id_event_and_one_line_of_json_then_a_blank_line():
    text = frame(3, "output", {"stream": "stdout", "text": "a\nb\r\n"})
    assert text.endswith("\n\n") and text.startswith("id: 3\nevent: output\ndata: ")
    assert data_of(text) == {"stream": "stdout", "text": "a\nb\r\n"}
    assert text.count("\n") == 4  # id, event, data, blank: newlines in the text are escaped


def test_unicode_is_kept_readable_and_separators_are_compact():
    text = frame(1, "output", {"text": "héllo ❄"})
    assert "héllo ❄" in text and ", " not in text and ": " not in text.split("data: ")[1]


# -- the stream ---------------------------------------------------------------------------
@aio
async def test_events_become_numbered_frames_in_order():
    source = Source(event("started", runner="r"), event("output", text="x"), event("finished"))
    frames = await collect(sse(source))
    assert [f.splitlines()[:2] for f in frames] == [
        ["id: 1", "event: started"],
        ["id: 2", "event: output"],
        ["id: 3", "event: finished"],
    ]
    assert data_of(frames[0]) == {"runner": "r"} and source.closed


@aio
async def test_an_empty_source_sends_nothing():
    assert await collect(sse(Source())) == []


@aio
async def test_a_keep_alive_comment_is_sent_while_nothing_happens():
    gate = asyncio.Event()
    source = Source(event("a"), "WAIT", event("b"), gate=gate)
    frames = []

    async def read():
        async for item in sse(source, heartbeat=0.05):
            frames.append(item)

    reader = asyncio.ensure_future(read())
    await asyncio.sleep(0.3)
    gate.set()
    await asyncio.wait_for(reader, 3)
    comments = [f for f in frames if f.startswith(":")]
    events = [f for f in frames if not f.startswith(":")]
    assert len(comments) >= 3 and comments[0] == ": keep-alive\n\n"
    assert [f.splitlines()[1] for f in events] == [
        "event: a",
        "event: b",
    ]  # no event lost or doubled


@aio
async def test_a_keep_alive_does_not_lose_the_event_that_was_being_waited_for():
    gate = asyncio.Event()
    source = Source("WAIT", event("late"), gate=gate)
    frames = []
    task = asyncio.ensure_future(_into(frames, sse(source, heartbeat=0.02)))
    await asyncio.sleep(0.1)
    gate.set()
    await asyncio.wait_for(task, 3)
    assert [f for f in frames if not f.startswith(":")][0].splitlines()[1] == "event: late"


async def _into(target, frames):
    async for item in frames:
        target.append(item)


@aio
async def test_without_a_heartbeat_it_simply_waits():
    gate = asyncio.Event()
    source = Source("WAIT", event("x"), gate=gate)
    frames = []
    task = asyncio.ensure_future(_into(frames, sse(source, heartbeat=0)))
    await asyncio.sleep(0.1)
    assert frames == []
    gate.set()
    await asyncio.wait_for(task, 3)
    assert len(frames) == 1


# -- errors -------------------------------------------------------------------------------
@aio
async def test_a_domain_error_mid_stream_becomes_an_error_event_and_a_clean_end():
    source = Source(event("started"), RunnerBusyError("too many cells"))
    frames = await collect(sse(source))
    assert [f.splitlines()[1] for f in frames] == ["event: started", "event: error"]
    assert data_of(frames[1]) == {"status": 429, "detail": "too many cells"}
    assert frames[1].startswith("id: 2\n")


@aio
async def test_each_family_of_domain_error_carries_its_status():
    frames = await collect(sse(Source(NotebookNotFoundError("no notebook 'x'"))))
    assert data_of(frames[0]) == {"status": 404, "detail": "no notebook 'x'"}


@aio
async def test_an_unexpected_error_is_reported_generically_and_then_raised_for_the_log():
    source = Source(event("started"), RuntimeError("secret internal detail"))
    frames = []
    with pytest.raises(RuntimeError, match="secret"):
        async for item in sse(source):
            frames.append(item)
    assert data_of(frames[-1]) == {"status": 500, "detail": "internal error"}
    assert "secret" not in "".join(frames)


# -- going away ---------------------------------------------------------------------------
@aio
async def test_cancelling_the_reader_cancels_the_source():
    gate = asyncio.Event()
    source = Source(event("a"), "WAIT", gate=gate)
    seen = []
    task = asyncio.ensure_future(_into(seen, sse(source, heartbeat=0.05)))
    await asyncio.sleep(0.15)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert source.cancelled and source.closed


@aio
async def test_closing_the_stream_early_closes_the_source():
    source = Source(event("a"), event("b"), event("c"))
    stream = sse(source)
    await stream.__anext__()
    await stream.aclose()
    assert source.closed


# -- priming ------------------------------------------------------------------------------
@aio
async def test_priming_raises_a_refusal_before_anything_can_be_sent():
    with pytest.raises(RunnerBusyError):
        await primed(Source(RunnerBusyError("busy")))


@aio
async def test_a_primed_source_still_yields_its_first_item_and_the_rest_in_order():
    items = [event("a"), event("b"), event("c")]
    source = Source(*items)
    result = await collect(await primed(source))
    assert result == items and source.closed


@aio
async def test_priming_an_empty_source_gives_an_empty_stream():
    assert await collect(await primed(Source())) == []


@aio
async def test_closing_a_primed_stream_closes_the_source():
    source = Source(event("a"), event("b"))
    stream = await primed(source)
    await stream.__anext__()
    await stream.aclose()
    assert source.closed


@aio
async def test_an_error_after_the_first_item_travels_through_the_primed_stream():
    stream = await primed(Source(event("a"), RunnerBusyError("later")))
    await stream.__anext__()
    with pytest.raises(RunnerBusyError):
        await stream.__anext__()
