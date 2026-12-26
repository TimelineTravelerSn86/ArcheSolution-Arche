"""The notebooks service: rules, ownership, optimistic revisions, running cells, import/export.

The store knows tables; this knows what a notebook *means*. Each public method is async and
moves one synchronous unit of work (validation plus one transaction) onto a worker thread
through ``DatabaseProtocol.run``, so the event loop is never blocked by sqlite.

Revisions: every change to a notebook's *content* (title, tags, cells) raises its ``revision``
by one. Callers may pass ``expected_revision`` to refuse an edit made on stale data. Saving
the output of a run is execution state, not content: it does not change the revision, so
running cells never conflicts with editing them.
"""

from __future__ import annotations

import asyncio
import re
import secrets
import time
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Sequence
from contextlib import aclosing
from dataclasses import replace
from typing import Any

from arche.core import DeferredLogger, LogTarget
from arche.ext.database import DatabaseProtocol
from nixstudio.notebooks.errors import (
    CellNotFoundError,
    InvalidNotebookError,
    LimitExceededError,
    NotebookNotFoundError,
    NotebooksUnavailableError,
    RevisionConflictError,
    UnknownFormatError,
)
from nixstudio.notebooks.events import (
    CellFinished,
    CellOutput,
    CellSkipped,
    CellStarted,
    NotebookEvent,
    RunDone,
)
from nixstudio.notebooks.models import (
    LIST_ORDERS,
    Cell,
    CellDraft,
    CellPatch,
    CellRun,
    CellType,
    Change,
    ExportedFile,
    FormatInfo,
    Insertion,
    LastRun,
    Notebook,
    NotebookDraft,
    NotebookHeader,
    NotebooksStats,
    NotebookSummary,
    Output,
    Page,
    SearchHit,
    TagCount,
)
from nixstudio.notebooks.properties import NotebooksConfig
from nixstudio.notebooks.protocols import NotebookFormat, NotebookStore
from nixstudio.notebooks.validation import Rules
from nixstudio.runner import (
    CellKind,
    EvalMode,
    Execution,
    RunEvent,
    RunnerDisabledError,
    RunnerProtocol,
    RunOutput,
    RunRequest,
    RunStarted,
    replay,
)
from nixstudio.scope.models import Program, Source
from nixstudio.scope.protocols import ScopeProtocol

_MAX_QUERY_CHARS = 200
_MAX_QUERY_WORDS = 10


def new_notebook_id() -> str:
    return secrets.token_hex(8)


def file_stem(text: str) -> str:
    """A safe file name stem from a title; letters of any script are kept."""
    stem = re.sub(r"[^\w.-]+", "-", text, flags=re.UNICODE).strip("-.")[:80]
    return stem or "notebook"


def title_from_filename(filename: str | None) -> str:
    """``"notes/My notebook.ipynb"`` -> ``"My notebook"`` (empty if there is nothing usable)."""
    if not filename:
        return ""
    name = filename.replace("\\", "/").rsplit("/", 1)[-1]
    return name.rsplit(".", 1)[0] if "." in name else name


class NotebookService:
    """Implements ``NotebooksProtocol``."""

    def __init__(
        self,
        config: NotebooksConfig,
        formats: Sequence[NotebookFormat],
        *,
        database: DatabaseProtocol | None = None,
        store: NotebookStore | None = None,
        runner: RunnerProtocol | None = None,
        logger: LogTarget | None = None,
        clock: Callable[[], float] = time.time,
        notebook_id: Callable[[], str] = new_notebook_id,
    ) -> None:
        self._config = config
        self._rules = Rules(config)
        self._formats = {fmt.name: fmt for fmt in formats}
        self._db = database
        self._store = store
        self._runner = runner
        self._scope: ScopeProtocol | None = None
        self._clock = clock
        self._new_notebook_id = notebook_id
        self._log = DeferredLogger()
        if logger is not None:
            self._log.attach(logger)

    # -- wiring (modules may be connected after the service exists) -------------------
    def attach_logger(self, logger: LogTarget) -> None:
        self._log.attach(logger)

    def use_storage(self, database: DatabaseProtocol, store: NotebookStore) -> None:
        self._db, self._store = database, store

    def use_runner(self, runner: RunnerProtocol | None) -> None:
        self._runner = runner

    def use_scope(self, scope: ScopeProtocol | None) -> None:
        self._scope = scope

    def _storage(self) -> tuple[DatabaseProtocol, NotebookStore]:
        if self._db is None or self._store is None:
            raise NotebooksUnavailableError("the database is not connected")
        return self._db, self._store

    @property
    def max_import_bytes(self) -> int:
        return self._config.max_import_bytes

    # -- notebooks ------------------------------------------------------------------
    async def create(
        self,
        owner: str,
        *,
        title: str | None = None,
        tags: Sequence[str] = (),
        cells: Sequence[CellDraft] = (),
    ) -> Notebook:
        notebook = self._build(owner, NotebookDraft(title, tuple(cells), tuple(tags)), "Untitled")
        await self._persist_new(notebook)
        self._log.info("notebook created", notebook=notebook.id, owner=owner, cells=len(cells))
        return notebook

    async def get(self, owner: str, notebook_id: str) -> Notebook:
        _, store = self._storage()
        notebook = await self._io(store.load, owner, notebook_id)
        if notebook is None:
            raise NotebookNotFoundError(f"no notebook {notebook_id!r}")
        return notebook  # type: ignore[no-any-return]

    async def list(
        self,
        owner: str,
        *,
        tag: str | None = None,
        query: str | None = None,
        order: str = "updated",
        limit: int | None = None,
        offset: int = 0,
    ) -> Page[NotebookSummary]:
        if order not in LIST_ORDERS:
            raise InvalidNotebookError(f"order must be one of: {', '.join(LIST_ORDERS)}")
        size, start = self._rules.limit(limit), self._rules.offset(offset)
        wanted = self._rules.tag(tag) if tag else None
        _, store = self._storage()
        items, total = await self._io(
            store.page, owner, tag=wanted, query=query, order=order, limit=size, offset=start
        )
        return Page(items, total, size, start)

    async def update(
        self,
        owner: str,
        notebook_id: str,
        *,
        title: str | None = None,
        tags: Sequence[str] | None = None,
        metadata: Any = None,
        expected_revision: int | None = None,
    ) -> NotebookSummary:
        rules = self._rules
        new_title = rules.title(title) if title is not None else None
        new_tags = rules.tags(tags) if tags is not None else None
        new_meta = rules.metadata(metadata) if metadata is not None else None

        def unit() -> NotebookSummary:
            db, store = self._storage()
            with db.transaction():
                header = self._header(store, owner, notebook_id, expected_revision)
                changed = replace(
                    header,
                    title=header.title if new_title is None else new_title,
                    tags=header.tags if new_tags is None else new_tags,
                    metadata=header.metadata if new_meta is None else new_meta,
                )
                if changed == header:
                    return header.summary()
                changed = replace(changed, revision=header.revision + 1, updated_at=self._clock())
                store.update_header(
                    notebook_id,
                    title=changed.title,
                    tags=changed.tags,
                    metadata=changed.metadata,
                    revision=changed.revision,
                    updated_at=changed.updated_at,
                )
                return changed.summary()

        summary: NotebookSummary = await self._io(unit)
        self._log.debug("notebook updated", notebook=notebook_id, revision=summary.revision)
        return summary

    async def delete(self, owner: str, notebook_id: str) -> None:
        _, store = self._storage()
        if not await self._io(store.delete, owner, notebook_id):
            raise NotebookNotFoundError(f"no notebook {notebook_id!r}")
        self._log.info("notebook deleted", notebook=notebook_id, owner=owner)

    async def erase_owner(self, owner: str) -> int:
        _, store = self._storage()
        removed: int = await self._io(store.delete_all, owner)
        self._log.info("notebooks erased", owner=owner, notebooks=removed)
        return removed

    async def duplicate(
        self, owner: str, notebook_id: str, *, title: str | None = None
    ) -> Notebook:
        wanted = self._rules.title(title) if title is not None else None

        def unit() -> Notebook:
            db, store = self._storage()
            with db.transaction():
                original = store.load(owner, notebook_id)
                if original is None:
                    raise NotebookNotFoundError(f"no notebook {notebook_id!r}")
                self._check_quota(store, owner)
                now = self._clock()
                copy = replace(
                    original,
                    id=self._new_notebook_id(),
                    title=wanted or self._copy_title(original.title),
                    revision=1,
                    created_at=now,
                    updated_at=now,
                )
                store.create(copy)
                return copy

        copy: Notebook = await self._io(unit)
        self._log.info("notebook duplicated", source=notebook_id, notebook=copy.id, owner=owner)
        return copy

    # -- cells ----------------------------------------------------------------------
    async def add_cell(
        self,
        owner: str,
        notebook_id: str,
        draft: CellDraft,
        *,
        index: int | None = None,
        expected_revision: int | None = None,
    ) -> Change:
        def unit() -> Change:
            db, store = self._storage()
            with db.transaction():
                header = self._header(store, owner, notebook_id, expected_revision)
                ids = list(store.cell_ids(notebook_id))
                self._rules.cell_count(len(ids) + 1)
                position = len(ids) if index is None else index
                if not 0 <= position <= len(ids):
                    raise InvalidNotebookError(f"index must be between 0 and {len(ids)}")
                cell = self._cell(draft, taken=set(ids))
                self._rules.notebook_bytes(
                    store.content_bytes(notebook_id) + len(cell.source.encode("utf-8"))
                )
                store.insert_cell(notebook_id, cell)
                if position != len(ids):
                    ids.insert(position, cell.id)
                    store.set_order(notebook_id, ids)
                return self._bumped(store, header, cell)

        return await self._io(unit)  # type: ignore[no-any-return]

    async def add_cells(
        self,
        owner: str,
        notebook_id: str,
        drafts: Sequence[CellDraft],
        *,
        index: int | None = None,
        expected_revision: int | None = None,
    ) -> Insertion:
        if not drafts:
            raise InvalidNotebookError("there are no cells to add")

        def unit() -> Insertion:
            db, store = self._storage()
            with db.transaction():
                header = self._header(store, owner, notebook_id, expected_revision)
                ids = list(store.cell_ids(notebook_id))
                self._rules.cell_count(len(ids) + len(drafts))
                position = len(ids) if index is None else index
                if not 0 <= position <= len(ids):
                    raise InvalidNotebookError(f"index must be between 0 and {len(ids)}")
                taken = set(ids)
                cells: list[Cell] = []
                for draft in drafts:
                    cell = self._cell(draft, taken=taken)
                    taken.add(cell.id)
                    cells.append(cell)
                added = sum(len(cell.source.encode("utf-8")) for cell in cells)
                self._rules.notebook_bytes(store.content_bytes(notebook_id) + added)
                for cell in cells:
                    store.insert_cell(notebook_id, cell)
                if position != len(ids):
                    store.set_order(
                        notebook_id, [*ids[:position], *(c.id for c in cells), *ids[position:]]
                    )
                change = self._bumped(store, header, None)
                return Insertion(change.revision, change.updated_at, tuple(cells))

        inserted: Insertion = await self._io(unit)
        self._log.debug("cells added", notebook=notebook_id, count=len(inserted.cells))
        return inserted

    async def update_cell(
        self,
        owner: str,
        notebook_id: str,
        cell_id: str,
        patch: CellPatch,
        *,
        expected_revision: int | None = None,
    ) -> Change:
        new_source = self._rules.source(patch.source) if patch.source is not None else None
        new_meta = self._rules.metadata(patch.metadata) if patch.metadata is not None else None

        def unit() -> Change:
            db, store = self._storage()
            with db.transaction():
                header = self._header(store, owner, notebook_id, expected_revision)
                cell = self._existing_cell(store, notebook_id, cell_id)
                kind = patch.kind or cell.kind
                source = cell.source if new_source is None else new_source
                if kind.runnable:
                    updated = replace(
                        cell,
                        kind=kind,
                        source=source,
                        mode=patch.mode or cell.mode,
                        json_output=cell.json_output
                        if patch.json_output is None
                        else patch.json_output,
                        metadata=cell.metadata if new_meta is None else new_meta,
                    )
                else:  # markdown has no run settings and no outputs
                    updated = replace(
                        cell,
                        kind=kind,
                        source=source,
                        mode=EvalMode.EVAL,
                        json_output=False,
                        execution_count=None,
                        outputs=(),
                        last_run=None,
                        metadata=cell.metadata if new_meta is None else new_meta,
                    )
                if updated == cell:
                    return Change(header.revision, header.updated_at, cell)
                grown = len(source.encode("utf-8")) - len(cell.source.encode("utf-8"))
                if grown > 0:
                    self._rules.notebook_bytes(store.content_bytes(notebook_id) + grown)
                store.save_cell(notebook_id, updated)
                return self._bumped(store, header, updated)

        return await self._io(unit)  # type: ignore[no-any-return]

    async def delete_cell(
        self, owner: str, notebook_id: str, cell_id: str, *, expected_revision: int | None = None
    ) -> Change:
        def unit() -> Change:
            db, store = self._storage()
            with db.transaction():
                header = self._header(store, owner, notebook_id, expected_revision)
                if not store.delete_cell(notebook_id, cell_id):
                    raise CellNotFoundError(f"no cell {cell_id!r} in this notebook")
                store.set_order(notebook_id, store.cell_ids(notebook_id))
                return self._bumped(store, header, None)

        return await self._io(unit)  # type: ignore[no-any-return]

    async def move_cell(
        self,
        owner: str,
        notebook_id: str,
        cell_id: str,
        index: int,
        *,
        expected_revision: int | None = None,
    ) -> Change:
        def unit() -> Change:
            db, store = self._storage()
            with db.transaction():
                header = self._header(store, owner, notebook_id, expected_revision)
                ids = list(store.cell_ids(notebook_id))
                if cell_id not in ids:
                    raise CellNotFoundError(f"no cell {cell_id!r} in this notebook")
                if not 0 <= index < len(ids):
                    raise InvalidNotebookError(f"index must be between 0 and {len(ids) - 1}")
                cell = self._existing_cell(store, notebook_id, cell_id)
                if ids[index] == cell_id:
                    return Change(header.revision, header.updated_at, cell)
                ids.remove(cell_id)
                ids.insert(index, cell_id)
                store.set_order(notebook_id, ids)
                return self._bumped(store, header, cell)

        return await self._io(unit)  # type: ignore[no-any-return]

    # -- running --------------------------------------------------------------------
    async def run_cell(
        self,
        owner: str,
        notebook_id: str,
        cell_id: str,
        *,
        timeout: float | None = None,
        bash: bool = True,
    ) -> CellRun:
        runner = self._need_runner()
        cell, program = await self._runnable_cell(owner, notebook_id, cell_id, bash=bash)
        request = self._request(cell, program, timeout)
        execution = await runner.run(request)  # a RunnerError saves nothing
        return await self._save_run(notebook_id, cell, self._in_cells(program, execution))

    async def stream_cell(
        self,
        owner: str,
        notebook_id: str,
        cell_id: str,
        *,
        timeout: float | None = None,
        bash: bool = True,
    ) -> AsyncGenerator[NotebookEvent]:
        runner = self._need_runner()
        cell, program = await self._runnable_cell(owner, notebook_id, cell_id, bash=bash)
        # messages about a composed program name its lines: hold them until they can be renamed
        composed = program is not None and bool(program.segments)
        request = self._request(cell, program, timeout)
        async with aclosing(self._events_of(runner, request)) as events:
            async for event in events:
                if isinstance(event, RunStarted):
                    yield CellStarted(cell.id, event.runner)
                elif isinstance(event, RunOutput):
                    if not (composed and event.stream == "stderr"):
                        yield CellOutput(cell.id, event.stream, event.text)
                else:
                    execution = self._in_cells(program, event.execution)
                    if composed and execution.stderr:
                        yield CellOutput(cell.id, "stderr", execution.stderr)
                    yield CellFinished(await self._save_run(notebook_id, cell, execution))

    async def stream_notebook(
        self,
        owner: str,
        notebook_id: str,
        *,
        cells: Sequence[str] | None = None,
        stop_on_error: bool = True,
        timeout: float | None = None,
        bash: bool = True,
    ) -> AsyncIterator[NotebookEvent]:
        self._need_runner()
        notebook = await self.get(owner, notebook_id)
        ran = failed = skipped = 0
        halted = False
        for cell in self._selection(notebook, cells):
            if halted:
                skipped += 1
                yield CellSkipped(cell.id, "an earlier cell failed")
                continue
            if cell.kind is CellType.BASH and not bash:  # not a failure: it is just not for them
                skipped += 1
                yield CellSkipped(cell.id, "bash cells are for signed-in accounts")
                continue
            try:
                async with aclosing(
                    self.stream_cell(owner, notebook_id, cell.id, timeout=timeout, bash=bash)
                ) as events:
                    async for event in events:
                        yield event
                        if isinstance(event, CellFinished):
                            ran += 1
                            if not event.run.execution.ok:
                                failed += 1
                                halted = stop_on_error
            except CellNotFoundError:  # deleted since the run began
                skipped += 1
                yield CellSkipped(cell.id, "the cell no longer exists")
        yield RunDone(ran, failed, skipped, stopped=halted and skipped > 0)

    def _need_runner(self) -> RunnerProtocol:
        if self._runner is None:
            raise NotebooksUnavailableError("cells cannot be run: no runner is connected")
        return self._runner

    async def _runnable_cell(
        self, owner: str, notebook_id: str, cell_id: str, *, bash: bool = True
    ) -> tuple[Cell, Program | None]:
        """The cell to run and, for a Nix cell when a scope is connected, its program."""
        _, store = self._storage()
        scope = self._scope

        def load() -> tuple[Cell, int, tuple[Source, ...]]:
            db, _ = self._storage()
            with db.transaction():  # the cell and those above it, as of one moment
                self._header(store, owner, notebook_id, None)
                cell = self._existing_cell(store, notebook_id, cell_id)
                if scope is None or cell.kind is not CellType.NIX:
                    return cell, 0, ()
                notebook = store.load(owner, notebook_id)
                cells = notebook.cells if notebook else ()
                numbered = tuple(enumerate(cells, start=1))
                number = next(n for n, other in numbered if other.id == cell_id)
                return (
                    cell,
                    number,
                    tuple(
                        Source(n, other.source)
                        for n, other in numbered
                        if other.kind is CellType.NIX
                    ),
                )

        cell, number, sources = await self._io(load)
        if not cell.kind.runnable:
            raise InvalidNotebookError("markdown cells cannot be run")
        if cell.kind is CellType.BASH and not bash:
            raise RunnerDisabledError("bash cells are for signed-in accounts, not demo accounts")
        program = scope.compose(sources, number) if scope is not None and sources else None
        return cell, program

    @staticmethod
    def _request(cell: Cell, program: Program | None, timeout: float | None) -> RunRequest:
        kind = CellKind(cell.kind.value)
        if program is None:
            return RunRequest(cell.source, kind, cell.mode, cell.json_output, timeout)
        mode = EvalMode.EVAL if program.defines else cell.mode  # names cannot be instantiated
        return RunRequest(
            program.code, kind, mode, cell.json_output, timeout, nixpkgs=program.nixpkgs
        )

    @staticmethod
    def _in_cells(program: Program | None, execution: Execution) -> Execution:
        """The execution, with Nix's line numbers turned back into the cells' own."""
        if program is None or not program.segments:
            return execution
        return replace(execution, stderr=program.relabel(execution.stderr))

    @staticmethod
    async def _events_of(runner: RunnerProtocol, request: RunRequest) -> AsyncGenerator[RunEvent]:
        """The runner's events; a runner that cannot stream reports everything at the end."""
        stream = getattr(runner, "stream", None)
        if stream is None:
            for event in replay(await runner.run(request)):
                yield event
            return
        async with aclosing(stream(request)) as events:
            async for event in events:
                yield event

    async def _save_run(self, notebook_id: str, cell: Cell, execution: Execution) -> CellRun:
        """Save a finished run with its cell, unless storing is off or the cell has changed."""
        if not self._config.store_outputs:
            return CellRun(cell, execution, stored=False)
        _, store = self._storage()
        last_run = LastRun.from_execution(execution, self._clock())
        saved: Cell | None = await self._io(
            store.record_run,
            notebook_id,
            cell.id,
            expected_source=cell.source,
            outputs=self._outputs_of(execution),
            last_run=last_run,
        )
        if saved is None:
            self._log.debug("run not stored: the cell changed meanwhile", cell=cell.id)
            return CellRun(cell, execution, stored=False)
        return CellRun(saved, execution, stored=True)

    @staticmethod
    def _selection(notebook: Notebook, wanted: Sequence[str] | None) -> Sequence[Cell]:
        """The cells to run, in notebook order."""
        if wanted is None:
            return [cell for cell in notebook.cells if cell.kind.runnable]
        by_id = {cell.id: cell for cell in notebook.cells}
        for cell_id in wanted:
            if cell_id not in by_id:
                raise CellNotFoundError(f"no cell {cell_id!r} in this notebook")
            if not by_id[cell_id].kind.runnable:
                raise InvalidNotebookError(f"cell {cell_id!r} is markdown and cannot be run")
        chosen = set(wanted)
        return [cell for cell in notebook.cells if cell.id in chosen]

    async def clear_outputs(self, owner: str, notebook_id: str, cell_id: str | None = None) -> int:
        def unit() -> int:
            db, store = self._storage()
            with db.transaction():
                self._header(store, owner, notebook_id, None)
                if cell_id is not None:
                    self._existing_cell(store, notebook_id, cell_id)
                return store.clear_outputs(notebook_id, cell_id, updated_at=self._clock())

        return await self._io(unit)  # type: ignore[no-any-return]

    # -- import and export ----------------------------------------------------------
    def formats(self) -> tuple[FormatInfo, ...]:
        return tuple(
            FormatInfo(f.name, f.extension, f.media_type, f.description)
            for f in self._formats.values()
        )

    async def export(self, owner: str, notebook_id: str, format: str = "ipynb") -> ExportedFile:
        chosen = self._format(format)
        notebook = await self.get(owner, notebook_id)
        content = await asyncio.get_running_loop().run_in_executor(None, chosen.dumps, notebook)
        self._log.info("notebook exported", notebook=notebook_id, format=chosen.name)
        return ExportedFile(
            file_stem(notebook.title) + chosen.extension, chosen.media_type, content
        )

    async def import_notebook(
        self,
        owner: str,
        content: str,
        *,
        format: str | None = None,
        filename: str | None = None,
        title: str | None = None,
    ) -> tuple[Notebook, tuple[str, ...]]:
        size, limit = len(content.encode("utf-8")), self._config.max_import_bytes
        if size > limit:
            raise LimitExceededError(f"the file is {size} bytes; the limit is {limit}")
        loop = asyncio.get_running_loop()
        chosen = await loop.run_in_executor(None, self._pick_format, content, format, filename)
        draft: NotebookDraft = await loop.run_in_executor(None, chosen.loads, content)
        fallback = title_from_filename(filename) or "Imported notebook"
        notebook = self._build(owner, replace(draft, title=title or draft.title), fallback)
        await self._persist_new(notebook)
        self._log.info(
            "notebook imported",
            notebook=notebook.id,
            owner=owner,
            format=chosen.name,
            cells=len(notebook.cells),
            warnings=len(draft.warnings),
        )
        return notebook, draft.warnings

    # -- tags and search ------------------------------------------------------------
    async def tags(self, owner: str) -> tuple[TagCount, ...]:
        _, store = self._storage()
        return await self._io(store.tags, owner)  # type: ignore[no-any-return]

    async def search(
        self,
        owner: str,
        query: str = "",
        *,
        tag: str | None = None,
        kind: str | None = None,
        limit: int | None = None,
    ) -> tuple[SearchHit, ...]:
        text = " ".join(query.split())
        wanted = self._rules.tag(tag) if tag else None
        if not text and wanted is None:
            raise InvalidNotebookError("give something to search for, or a tag")
        if len(text) > _MAX_QUERY_CHARS or len(text.split()) > _MAX_QUERY_WORDS:
            raise InvalidNotebookError(
                f"search at most {_MAX_QUERY_WORDS} words ({_MAX_QUERY_CHARS} characters)"
            )
        if kind is not None and kind not in {str(k) for k in CellType}:
            raise InvalidNotebookError("kind must be markdown, nix or bash")
        _, store = self._storage()
        return await self._io(  # type: ignore[no-any-return]
            store.search,
            owner,
            text,
            tag=wanted,
            kind=kind,
            limit=self._rules.limit(limit),
        )

    def stats(self) -> NotebooksStats:
        _, store = self._storage()
        return store.stats()

    # -- internals ------------------------------------------------------------------
    async def _io(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
        db, _ = self._storage()
        return await db.run(fn, *args, **kwargs)

    async def _persist_new(self, notebook: Notebook) -> None:
        def unit() -> None:
            db, store = self._storage()
            with db.transaction():
                self._check_quota(store, notebook.owner)
                store.create(notebook)

        await self._io(unit)

    def _check_quota(self, store: NotebookStore, owner: str) -> None:
        limit = self._config.max_notebooks
        if store.count(owner) >= limit:
            raise LimitExceededError(f"you already have {limit} notebooks, which is the limit")

    def _header(
        self, store: NotebookStore, owner: str, notebook_id: str, expected: int | None
    ) -> NotebookHeader:
        header = store.header(owner, notebook_id)
        if header is None:
            raise NotebookNotFoundError(f"no notebook {notebook_id!r}")
        if expected is not None and expected != header.revision:
            raise RevisionConflictError(expected, header.revision)
        return header

    @staticmethod
    def _existing_cell(store: NotebookStore, notebook_id: str, cell_id: str) -> Cell:
        cell = store.get_cell(notebook_id, cell_id)
        if cell is None:
            raise CellNotFoundError(f"no cell {cell_id!r} in this notebook")
        return cell

    def _bumped(self, store: NotebookStore, header: NotebookHeader, cell: Cell | None) -> Change:
        revision, now = header.revision + 1, self._clock()
        store.touch(header.id, revision=revision, updated_at=now)
        return Change(revision, now, cell)

    def _copy_title(self, title: str) -> str:
        suffix = " (copy)"
        room = self._config.max_title_length - len(suffix)
        return title[:room].rstrip() + suffix

    def _format(self, name: str) -> NotebookFormat:
        chosen = self._formats.get(name.lower())
        if chosen is None:
            raise UnknownFormatError(
                f"unknown format {name!r}; use one of: {', '.join(self._formats)}"
            )
        return chosen

    def _pick_format(self, content: str, name: str | None, filename: str | None) -> NotebookFormat:
        """The stated format, else the file extension, else the first format that recognises
        the content. The last format is the catch-all (the plain-text one accepts anything), so
        it is only used when the name says nothing: a ``.json`` full of garbage must fail as
        JSON, not turn into a Nix cell."""
        if name:
            return self._format(name)
        extension = "." + filename.rsplit(".", 1)[1].lower() if filename and "." in filename else ""
        formats = list(self._formats.values())
        structured = formats[:-1]
        named = [f for f in formats if f.extension == extension]
        if named:
            # a .json may hold a notebook of either JSON kind, so let the content choose
            for fmt in (*named, *structured):
                if fmt.sniff(content):
                    return fmt
            return named[0]  # nothing recognised it: fail with this format's own message
        for fmt in formats:
            if fmt.sniff(content):
                return fmt
        raise UnknownFormatError("this file is not in a format Nix Studio can read")

    def _build(self, owner: str, draft: NotebookDraft, default_title: str) -> Notebook:
        """Validate a draft and make a notebook of it (touches no storage)."""
        rules = self._rules
        title = rules.title(draft.title if draft.title is not None else default_title)
        tags = rules.tags(draft.tags)
        rules.cell_count(len(draft.cells))
        taken: set[str] = set()
        cells: list[Cell] = []
        for item in draft.cells:
            cell = self._cell(item, taken)
            taken.add(cell.id)
            cells.append(cell)
        rules.notebook_bytes(sum(len(c.source.encode("utf-8")) for c in cells))
        now = self._clock()
        return Notebook(
            id=self._new_notebook_id(),
            owner=owner,
            title=title,
            cells=tuple(cells),
            tags=tags,
            metadata=rules.metadata(draft.metadata),
            revision=1,
            execution_counter=max((c.execution_count or 0 for c in cells), default=0),
            created_at=now,
            updated_at=now,
        )

    def _cell(self, draft: CellDraft, taken: set[str]) -> Cell:
        rules = self._rules
        try:
            kind = CellType(draft.kind)
        except ValueError:
            raise InvalidNotebookError(
                f"unknown cell kind {draft.kind!r} (use markdown, nix or bash)"
            ) from None
        try:
            mode = EvalMode(draft.mode)
        except ValueError:
            raise InvalidNotebookError(
                f"unknown mode {draft.mode!r} (use eval or instantiate)"
            ) from None
        cell_id = rules.cell_id(draft.id, taken)
        source = rules.source(draft.source)
        metadata = rules.metadata(draft.metadata)
        if not kind.runnable:
            return Cell(cell_id, kind, source, metadata=metadata)
        return Cell(
            id=cell_id,
            kind=kind,
            source=source,
            mode=mode,
            json_output=bool(draft.json_output),
            execution_count=draft.execution_count,
            outputs=self._clip(draft.outputs),
            last_run=draft.last_run,
            metadata=metadata,
        )

    def _outputs_of(self, execution: Execution) -> tuple[Output, ...]:
        found = []
        if execution.stdout:
            found.append(Output("stdout", execution.stdout))
        if execution.stderr:
            found.append(Output("stderr", execution.stderr))
        return self._clip(found)

    def _clip(self, outputs: Sequence[Output]) -> tuple[Output, ...]:
        """Cut each stream to ``notebooks_max_output_bytes`` (never mid-character)."""
        limit = self._config.max_output_bytes
        clipped = []
        for output in outputs:
            data = output.text.encode("utf-8")
            if len(data) > limit:
                text = data[:limit].decode("utf-8", errors="ignore")
                clipped.append(Output(output.stream, text))
            else:
                clipped.append(output)
        return tuple(clipped)
