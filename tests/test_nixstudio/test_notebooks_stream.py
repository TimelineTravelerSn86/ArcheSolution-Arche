"""Streaming the run of a stored cell, and of a whole notebook."""

import asyncio
import shutil
from types import SimpleNamespace

import pytest

from arche.engine.presets import standard
from arche.ext.database import DatabaseApi
from arche.settings import EnvSource, SettingsApi
from nixstudio.notebooks import (
    CellDraft,
    CellFinished,
    CellNotFoundError,
    CellOutput,
    CellPatch,
    CellSkipped,
    CellStarted,
    CellType,
    InvalidNotebookError,
    NotebookNotFoundError,
    NotebooksApi,
    NotebooksProtocol,
    NotebooksUnavailableError,
    RunDone,
)
from nixstudio.runner import (
    Execution,
    RunFinished,
    RunnerApi,
    RunnerBusyError,
    RunOutput,
    RunStarted,
)

OWNER = "demo"
needs_bash = pytest.mark.skipif(shutil.which("bash") is None, reason="bash is not installed")


def scenario(env=None):
    def decorate(body):
        def test():
            environ = {
                "ARCHE_LOG_CONSOLE": "false",
                "ARCHE_DB_PATH": ":memory:",
                "ARCHE_RUNNER_MODE": "simulated",
                **(env or {}),
            }
            settings_api = SettingsApi(sources=[EnvSource(environ=environ)])
            engine = standard(settings=settings_api)
            engine.use(DatabaseApi()).use(RunnerApi()).use(NotebooksApi())

            async def main():
                async with engine:
                    return await body(engine.get(NotebooksProtocol), SimpleNamespace(engine=engine))

            return asyncio.run(main())

        test.__name__, test.__doc__ = body.__name__, body.__doc__
        return test

    return decorate


def nix(source="1 + 1", **kw):
    return CellDraft(CellType.NIX, source, **kw)


def bash(source):
    return CellDraft(CellType.BASH, source)


def md(source="# note"):
    return CellDraft(CellType.MARKDOWN, source)


async def collect(events):
    return [event async for event in events]


def kinds(events):
    return [type(e).__name__ for e in events]


class StreamRunner:
    """A runner the test drives. ``outcome(request)`` -> (chunks, Execution)."""

    def __init__(self, outcome=None, during=None, error=None):
        self.outcome = outcome or (lambda request: ((("stdout", "out\n"),), self.done()))
        self.during, self.error = during, error
        self.requests, self.closed = [], 0

    @staticmethod
    def done(code=0, stdout="out\n", **kw):
        return Execution("fake", "cmd", stdout, "", code, 1.0, **kw)

    def stream(self, request):
        return self._stream(request)

    async def _stream(self, request):
        self.requests.append(request)
        try:
            if self.error is not None:
                raise self.error
            chunks, execution = self.outcome(request)
            yield RunStarted("fake")
            for stream, text in chunks:
                yield RunOutput(stream, text)
                await asyncio.sleep(0)
            if self.during is not None:
                await self.during(request)
            yield RunFinished(execution)
        finally:
            self.closed += 1

    async def run(self, request):  # the plain path, for completeness
        return self.outcome(request)[1]


class OnlyRun:
    """A runner with no ``stream`` at all: the service must still cope."""

    async def run(self, request):
        return Execution("plain", "cmd", "hello\n", "warn\n", 0, 3.0)


# -- one cell -----------------------------------------------------------------------------
@scenario()
async def test_a_cell_streams_started_output_and_the_saved_result(svc, ctx):
    notebook = await svc.create(OWNER, cells=[nix("let x = 2; in x * 21")])
    cid = notebook.cells[0].id
    events = await collect(svc.stream_cell(OWNER, notebook.id, cid))
    assert kinds(events) == ["CellStarted", "CellOutput", "CellFinished"]
    assert events[0] == CellStarted(cid, "simulated")
    assert events[1] == CellOutput(cid, "stdout", "42\n")
    run = events[2].run
    assert run.stored and run.cell.execution_count == 1 and run.cell.outputs[0].text == "42\n"
    saved = await svc.get(OWNER, notebook.id)
    assert saved.cells[0] == run.cell and saved.revision == 1  # a run is not a content change


@scenario()
async def test_every_event_says_which_cell_and_serialises_to_plain_data(svc, ctx):
    notebook = await svc.create(OWNER, cells=[nix("1 + 1")])
    cid = notebook.cells[0].id
    started, output, finished = await collect(svc.stream_cell(OWNER, notebook.id, cid))
    assert (started.name, output.name, finished.name) == ("started", "output", "finished")
    assert started.to_dict() == {"cell_id": cid, "runner": "simulated"}
    assert output.to_dict() == {"cell_id": cid, "stream": "stdout", "text": "2\n"}
    data = finished.to_dict()
    assert data["cell_id"] == cid and data["stored"] is True
    assert data["cell"]["outputs"][0]["text"] == "2\n" and data["execution"]["ok"] is True


@needs_bash
@scenario(
    {
        "ARCHE_RUNNER_MODE": "subprocess",
        "ARCHE_RUNNER_BASH_ENABLED": "true",
        "ARCHE_RUNNER_SANDBOX": "none",
    }
)
async def test_a_real_cell_streams_live_and_what_is_saved_is_what_was_streamed(svc, ctx):
    notebook = await svc.create(
        OWNER, cells=[bash("echo one; sleep 0.3; echo two >&2; echo three")]
    )
    cid = notebook.cells[0].id
    seen, arrival = [], []
    loop = asyncio.get_running_loop()
    started = loop.time()
    async for event in svc.stream_cell(OWNER, notebook.id, cid):
        if isinstance(event, CellOutput):
            seen.append((event.stream, event.text))
            arrival.append(loop.time() - started)
    assert ("stdout", "one\n") in seen and ("stderr", "two\n") in seen
    assert arrival[0] < 0.25 < arrival[-1]  # the first line did not wait for the last
    saved = (await svc.get(OWNER, notebook.id)).cells[0]
    assert saved.outputs[0].text == "one\nthree\n" and saved.outputs[1].text == "two\n"


@scenario()
async def test_refusals_are_raised_before_the_first_event(svc, ctx):
    notebook = await svc.create(OWNER, cells=[md(), nix()])
    text, code = notebook.cells
    cases = [
        (svc.stream_cell(OWNER, notebook.id, text.id), InvalidNotebookError),
        (svc.stream_cell(OWNER, notebook.id, "ghost"), CellNotFoundError),
        (svc.stream_cell(OWNER, "nope", code.id), NotebookNotFoundError),
        (svc.stream_cell("someone-else", notebook.id, code.id), NotebookNotFoundError),
    ]
    for events, error in cases:
        with pytest.raises(error):
            await events.__anext__()
    svc.use_runner(None)
    with pytest.raises(NotebooksUnavailableError, match="no runner"):
        await svc.stream_cell(OWNER, notebook.id, code.id).__anext__()
    svc.use_runner(StreamRunner(error=RunnerBusyError("too many cells")))
    with pytest.raises(RunnerBusyError):
        await svc.stream_cell(OWNER, notebook.id, code.id).__anext__()


@scenario()
async def test_the_cell_is_run_as_it_is_stored(svc, ctx):
    runner = StreamRunner()
    svc.use_runner(runner)
    notebook = await svc.create(OWNER, cells=[nix("derivation {}", json_output=True)])
    await collect(svc.stream_cell(OWNER, notebook.id, notebook.cells[0].id, timeout=2.5))
    (request,) = runner.requests
    assert (request.code, str(request.kind), request.json_output, request.timeout) == (
        "derivation {}",
        "nix",
        True,
        2.5,
    )


@scenario()
async def test_closing_the_stream_cancels_the_run_and_saves_nothing(svc, ctx):
    runner = StreamRunner(
        outcome=lambda r: ((("stdout", "partial\n"),) * 3, StreamRunner.done()),
        during=lambda r: asyncio.sleep(30),
    )
    notebook = await svc.create(OWNER, cells=[nix("1 + 1")])
    cid = notebook.cells[0].id
    await svc.run_cell(OWNER, notebook.id, cid)  # a previous run, with its output
    before = (await svc.get(OWNER, notebook.id)).cells[0]
    svc.use_runner(runner)
    stream = svc.stream_cell(OWNER, notebook.id, cid)
    seen = [await stream.__anext__() for _ in range(3)]
    assert isinstance(seen[0], CellStarted) and isinstance(seen[2], CellOutput)
    await stream.aclose()
    assert runner.closed == 1  # the runner's own stream was closed with ours
    after = (await svc.get(OWNER, notebook.id)).cells[0]
    assert after == before and after.execution_count == 1  # the old output stays; no number spent


@scenario()
async def test_cancelling_the_reader_closes_the_runners_stream_too(svc, ctx):
    hold = asyncio.Event()

    async def wait_forever(request):
        await hold.wait()

    runner = StreamRunner(during=wait_forever)
    svc.use_runner(runner)
    notebook = await svc.create(OWNER, cells=[nix()])

    async def read():
        async for _ in svc.stream_cell(OWNER, notebook.id, notebook.cells[0].id):
            pass

    reader = asyncio.ensure_future(read())
    await asyncio.sleep(0.05)
    reader.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reader
    assert runner.closed == 1


@scenario()
async def test_a_cell_edited_while_it_runs_is_reported_but_not_saved(svc, ctx):
    notebook = await svc.create(OWNER, cells=[nix("old")])
    cid = notebook.cells[0].id

    async def edit(request):
        await svc.update_cell(OWNER, notebook.id, cid, CellPatch(source="new"))

    svc.use_runner(StreamRunner(during=edit))
    events = await collect(svc.stream_cell(OWNER, notebook.id, cid))
    assert events[-1].run.stored is False and events[-1].run.execution.stdout == "out\n"
    after = (await svc.get(OWNER, notebook.id)).cells[0]
    assert (after.source, after.outputs, after.execution_count) == ("new", (), None)


@scenario({"ARCHE_NOTEBOOKS_STORE_OUTPUTS": "false"})
async def test_saving_can_be_switched_off_for_streams_too(svc, ctx):
    notebook = await svc.create(OWNER, cells=[nix("1 + 1")])
    events = await collect(svc.stream_cell(OWNER, notebook.id, notebook.cells[0].id))
    assert events[-1].run.stored is False
    assert (await svc.get(OWNER, notebook.id)).cells[0].outputs == ()


@scenario()
async def test_a_runner_that_cannot_stream_still_works_with_everything_at_the_end(svc, ctx):
    svc.use_runner(OnlyRun())
    notebook = await svc.create(OWNER, cells=[nix()])
    events = await collect(svc.stream_cell(OWNER, notebook.id, notebook.cells[0].id))
    assert kinds(events) == ["CellStarted", "CellOutput", "CellOutput", "CellFinished"]
    assert [(e.stream, e.text) for e in events[1:3]] == [
        ("stdout", "hello\n"),
        ("stderr", "warn\n"),
    ]
    assert events[-1].run.stored and events[-1].run.cell.last_run.runner == "plain"


# -- a whole notebook ---------------------------------------------------------------------
@scenario()
async def test_a_notebook_runs_its_code_cells_in_order_and_skips_text(svc, ctx):
    notebook = await svc.create(OWNER, cells=[md(), nix("1 + 1"), md("# between"), nix('"hello"')])
    _, first, _, second = notebook.cells
    events = await collect(svc.stream_notebook(OWNER, notebook.id))
    assert kinds(events) == ["CellStarted", "CellOutput", "CellFinished"] * 2 + ["RunDone"]
    assert [e.cell_id for e in events if isinstance(e, CellStarted)] == [first.id, second.id]
    assert events[-1] == RunDone(ran=2, failed=0, skipped=0, stopped=False)
    saved = await svc.get(OWNER, notebook.id)
    assert [c.execution_count for c in saved.cells] == [None, 1, None, 2]  # numbered in run order
    assert saved.revision == 1


@scenario()
async def test_a_failing_cell_stops_the_rest_by_default(svc, ctx):
    notebook = await svc.create(
        OWNER, cells=[nix("1 + 1"), nix("not nix at all"), nix('"hello"'), nix("2")]
    )
    a, b, c, d = (cell.id for cell in notebook.cells)
    events = await collect(svc.stream_notebook(OWNER, notebook.id))
    skipped = [e for e in events if isinstance(e, CellSkipped)]
    assert [(e.cell_id, e.reason) for e in skipped] == [
        (c, "an earlier cell failed"),
        (d, "an earlier cell failed"),
    ]
    assert events[-1] == RunDone(ran=2, failed=1, skipped=2, stopped=True)
    saved = {cell.id: cell for cell in (await svc.get(OWNER, notebook.id)).cells}
    assert saved[b].last_run.exit_code == 1 and saved[c].outputs == ()


@scenario()
async def test_it_can_carry_on_after_a_failure(svc, ctx):
    notebook = await svc.create(OWNER, cells=[nix("not nix"), nix("1 + 1")])
    events = await collect(svc.stream_notebook(OWNER, notebook.id, stop_on_error=False))
    assert events[-1] == RunDone(ran=2, failed=1, skipped=0, stopped=False)
    assert not [e for e in events if isinstance(e, CellSkipped)]


@scenario()
async def test_a_timeout_counts_as_a_failure(svc, ctx):
    timed_out = StreamRunner.done(None, "", timed_out=True)
    svc.use_runner(StreamRunner(outcome=lambda r: ((), timed_out)))
    notebook = await svc.create(OWNER, cells=[nix("a"), nix("b")])
    events = await collect(svc.stream_notebook(OWNER, notebook.id))
    assert events[-1] == RunDone(ran=1, failed=1, skipped=1, stopped=True)


@scenario()
async def test_a_failure_in_the_last_cell_is_not_a_stop(svc, ctx):
    notebook = await svc.create(OWNER, cells=[nix("1 + 1"), nix("not nix")])
    events = await collect(svc.stream_notebook(OWNER, notebook.id))
    assert events[-1] == RunDone(ran=2, failed=1, skipped=0, stopped=False)


@scenario()
async def test_only_the_chosen_cells_run_and_in_notebook_order(svc, ctx):
    notebook = await svc.create(OWNER, cells=[nix("1 + 1"), nix('"hello"'), nix("2")])
    a, b, c = (cell.id for cell in notebook.cells)
    events = await collect(svc.stream_notebook(OWNER, notebook.id, cells=[c, a]))
    assert [e.cell_id for e in events if isinstance(e, CellStarted)] == [a, c]
    assert events[-1].ran == 2
    nothing = await collect(svc.stream_notebook(OWNER, notebook.id, cells=[]))
    assert nothing == [RunDone(0, 0, 0, False)]


@scenario()
async def test_a_notebook_with_nothing_to_run_just_says_done(svc, ctx):
    notebook = await svc.create(OWNER, cells=[md()])
    assert await collect(svc.stream_notebook(OWNER, notebook.id)) == [RunDone(0, 0, 0, False)]
    empty = await svc.create(OWNER)
    assert await collect(svc.stream_notebook(OWNER, empty.id)) == [RunDone(0, 0, 0, False)]


@scenario()
async def test_a_bad_selection_or_notebook_is_refused_before_any_event(svc, ctx):
    notebook = await svc.create(OWNER, cells=[md(), nix()])
    text = notebook.cells[0].id
    with pytest.raises(CellNotFoundError, match="ghost"):
        await svc.stream_notebook(OWNER, notebook.id, cells=["ghost"]).__anext__()
    with pytest.raises(InvalidNotebookError, match="markdown"):
        await svc.stream_notebook(OWNER, notebook.id, cells=[text]).__anext__()
    # a bad id anywhere in the list refuses the whole run: nothing runs before the refusal
    original, runner = svc._runner, StreamRunner()
    svc.use_runner(runner)
    code_first = await svc.create(OWNER, cells=[nix(), md()])  # the text cell comes after the code
    run_me, text_after = (cell.id for cell in code_first.cells)
    for chosen, error in (
        ([run_me, text_after], InvalidNotebookError),
        ([run_me, "ghost"], CellNotFoundError),
    ):
        with pytest.raises(error):
            await svc.stream_notebook(OWNER, code_first.id, cells=chosen).__anext__()
    assert runner.requests == []
    svc.use_runner(original)
    with pytest.raises(NotebookNotFoundError):
        await svc.stream_notebook("someone-else", notebook.id).__anext__()
    svc.use_runner(None)
    with pytest.raises(NotebooksUnavailableError):
        await svc.stream_notebook(OWNER, notebook.id).__anext__()


@scenario()
async def test_a_notebook_run_without_a_runner_is_refused_even_if_there_is_nothing_to_run(svc, ctx):
    svc.use_runner(None)
    notebook = await svc.create(OWNER, cells=[md()])
    with pytest.raises(NotebooksUnavailableError, match="no runner"):
        await svc.stream_notebook(OWNER, notebook.id).__anext__()


@scenario()
async def test_a_cell_deleted_during_the_run_is_skipped_with_a_reason(svc, ctx):
    notebook = await svc.create(OWNER, cells=[nix("a"), nix("b"), nix("c")])
    first, second, third = (cell.id for cell in notebook.cells)

    async def delete_the_second(request):
        if request.code == "a":
            await svc.delete_cell(OWNER, notebook.id, second)

    svc.use_runner(StreamRunner(during=delete_the_second))
    events = await collect(svc.stream_notebook(OWNER, notebook.id))
    skipped = [e for e in events if isinstance(e, CellSkipped)]
    assert [(e.cell_id, e.reason) for e in skipped] == [(second, "the cell no longer exists")]
    assert [e.cell_id for e in events if isinstance(e, CellFinished)] == [first, third]
    assert events[-1] == RunDone(ran=2, failed=0, skipped=1, stopped=False)


@scenario()
async def test_closing_a_notebook_run_stops_after_the_current_cell_and_runs_no_more(svc, ctx):
    runner = StreamRunner(during=lambda r: asyncio.sleep(30))
    svc.use_runner(runner)
    notebook = await svc.create(OWNER, cells=[nix("a"), nix("b"), nix("c")])
    stream = svc.stream_notebook(OWNER, notebook.id)
    assert isinstance(await stream.__anext__(), CellStarted)
    await stream.aclose()
    assert [r.code for r in runner.requests] == ["a"] and runner.closed == 1
    assert all(c.outputs == () for c in (await svc.get(OWNER, notebook.id)).cells)


@scenario()
async def test_a_runner_that_becomes_busy_part_way_ends_the_stream_with_that_error(svc, ctx):
    calls = []

    class BusyAfterOne(StreamRunner):
        def stream(self, request):
            calls.append(request.code)
            if len(calls) > 1:
                raise RunnerBusyError("too many cells")
            return super().stream(request)

    svc.use_runner(BusyAfterOne())
    notebook = await svc.create(OWNER, cells=[nix("a"), nix("b")])
    seen = []
    with pytest.raises(RunnerBusyError):
        async for event in svc.stream_notebook(OWNER, notebook.id):
            seen.append(type(event).__name__)
    assert seen == [
        "CellStarted",
        "CellOutput",
        "CellFinished",
    ]  # the first cell completed and saved
    assert (await svc.get(OWNER, notebook.id)).cells[0].outputs != ()


@scenario()
async def test_two_notebooks_can_run_at_once_with_their_own_numbering(svc, ctx):
    one = await svc.create(OWNER, cells=[nix("1 + 1"), nix('"hello"')])
    two = await svc.create(OWNER, cells=[nix("builtins.length [ 1 2 3 ]"), nix("1 + 1")])
    runs = await asyncio.gather(
        collect(svc.stream_notebook(OWNER, one.id)), collect(svc.stream_notebook(OWNER, two.id))
    )
    assert all(r[-1].ran == 2 for r in runs)
    for notebook in (one, two):
        counts = [c.execution_count for c in (await svc.get(OWNER, notebook.id)).cells]
        assert sorted(counts) == [1, 2]


@needs_bash
@scenario(
    {
        "ARCHE_RUNNER_MODE": "subprocess",
        "ARCHE_RUNNER_BASH_ENABLED": "true",
        "ARCHE_RUNNER_SANDBOX": "none",
    }
)
async def test_a_real_notebook_run_streams_each_cell_and_stops_at_the_failure(svc, ctx):
    notebook = await svc.create(
        OWNER, cells=[bash("echo first"), bash("echo oops >&2; exit 4"), bash("echo never")]
    )
    events = await collect(svc.stream_notebook(OWNER, notebook.id))
    finished = [e for e in events if isinstance(e, CellFinished)]
    assert [e.run.cell.last_run.exit_code for e in finished] == [0, 4]
    assert events[-1] == RunDone(ran=2, failed=1, skipped=1, stopped=True)
    third = (await svc.get(OWNER, notebook.id)).cells[2]
    assert third.outputs == () and third.execution_count is None
