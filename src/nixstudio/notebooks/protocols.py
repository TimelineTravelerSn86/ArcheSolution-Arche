"""Every contract of the notebooks module."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from typing import Any, Protocol, runtime_checkable

from nixstudio.notebooks.events import NotebookEvent
from nixstudio.notebooks.models import (
    Cell,
    CellDraft,
    CellPatch,
    CellRun,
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


@runtime_checkable
class NotebooksSettings(Protocol):
    """The settings this module reserves (missing keys fall back to ``NotebooksConfig``)."""

    @property
    def notebooks_max_notebooks(self) -> int: ...

    @property
    def notebooks_max_cells(self) -> int: ...

    @property
    def notebooks_max_cell_bytes(self) -> int: ...

    @property
    def notebooks_max_notebook_bytes(self) -> int: ...

    @property
    def notebooks_max_import_bytes(self) -> int: ...

    @property
    def notebooks_max_metadata_bytes(self) -> int: ...

    @property
    def notebooks_max_title_length(self) -> int: ...

    @property
    def notebooks_max_tags(self) -> int: ...

    @property
    def notebooks_max_tag_length(self) -> int: ...

    @property
    def notebooks_max_output_bytes(self) -> int: ...

    @property
    def notebooks_default_page_size(self) -> int: ...

    @property
    def notebooks_max_page_size(self) -> int: ...

    @property
    def notebooks_store_outputs(self) -> bool: ...


@runtime_checkable
class NotebookStore(Protocol):
    """Where notebooks live. Every method is synchronous and atomic on its own; the service
    combines several in one transaction when an edit needs more than one. Methods that take a
    ``notebook_id`` without an owner expect the caller to have authorised it via ``header``."""

    def create(self, notebook: Notebook) -> None: ...

    def header(self, owner: str, notebook_id: str) -> NotebookHeader | None: ...

    def load(self, owner: str, notebook_id: str) -> Notebook | None: ...

    def page(
        self,
        owner: str,
        *,
        tag: str | None,
        query: str | None,
        order: str,
        limit: int,
        offset: int,
    ) -> tuple[tuple[NotebookSummary, ...], int]: ...

    def count(self, owner: str) -> int: ...

    def delete(self, owner: str, notebook_id: str) -> bool: ...

    def delete_all(self, owner: str) -> int:
        """Delete every notebook of one owner (cells and tags too); returns how many."""
        ...

    def update_header(
        self,
        notebook_id: str,
        *,
        title: str,
        tags: Sequence[str],
        metadata: Mapping[str, object],
        revision: int,
        updated_at: float,
    ) -> None: ...

    def touch(self, notebook_id: str, *, revision: int, updated_at: float) -> None: ...

    def cell_ids(self, notebook_id: str) -> tuple[str, ...]: ...

    def get_cell(self, notebook_id: str, cell_id: str) -> Cell | None: ...

    def insert_cell(self, notebook_id: str, cell: Cell) -> None: ...

    def save_cell(self, notebook_id: str, cell: Cell) -> bool: ...

    def delete_cell(self, notebook_id: str, cell_id: str) -> bool: ...

    def set_order(self, notebook_id: str, cell_ids: Sequence[str]) -> None: ...

    def content_bytes(self, notebook_id: str) -> int: ...

    def record_run(
        self,
        notebook_id: str,
        cell_id: str,
        *,
        expected_source: str,
        outputs: Sequence[Output],
        last_run: LastRun,
    ) -> Cell | None: ...

    def clear_outputs(self, notebook_id: str, cell_id: str | None, *, updated_at: float) -> int: ...

    def tags(self, owner: str) -> tuple[TagCount, ...]: ...

    def search(
        self,
        owner: str,
        query: str,
        *,
        tag: str | None,
        kind: str | None,
        limit: int,
    ) -> tuple[SearchHit, ...]: ...

    def stats(self) -> NotebooksStats: ...


@runtime_checkable
class RowCodec(Protocol):
    """How the parts of a cell that live in database columns are written and read back."""

    def dump_outputs(self, outputs: Sequence[Output]) -> str: ...

    def load_outputs(self, text: str | None) -> tuple[Output, ...]: ...

    def dump_last_run(self, run: LastRun | None) -> str | None: ...

    def load_last_run(self, text: str | None) -> LastRun | None: ...

    def dump_metadata(self, metadata: Mapping[str, Any]) -> str: ...

    def load_metadata(self, text: str | None) -> dict[str, Any]: ...


@runtime_checkable
class NotebookFormat(Protocol):
    """One way to turn a notebook into a file and back."""

    @property
    def name(self) -> str: ...

    @property
    def extension(self) -> str: ...

    @property
    def media_type(self) -> str: ...

    @property
    def description(self) -> str: ...

    def dumps(self, notebook: Notebook) -> str: ...

    def loads(self, text: str) -> NotebookDraft:
        """Raises ``ImportFormatError`` when ``text`` is not a notebook of this format."""
        ...

    def sniff(self, text: str) -> bool:
        """A cheap guess whether ``text`` is this format, for imports with no stated format."""
        ...


@runtime_checkable
class NotebooksProtocol(Protocol):
    """What the API and other modules depend on. Every method takes the ``owner`` the work is
    done for; a notebook of another owner does not exist as far as the caller can tell."""

    @property
    def max_import_bytes(self) -> int:
        """The largest file ``import_notebook`` accepts (so a caller can stop reading early)."""
        ...

    async def create(
        self,
        owner: str,
        *,
        title: str | None = None,
        tags: Sequence[str] = (),
        cells: Sequence[CellDraft] = (),
    ) -> Notebook: ...

    async def get(self, owner: str, notebook_id: str) -> Notebook: ...

    async def list(
        self,
        owner: str,
        *,
        tag: str | None = None,
        query: str | None = None,
        order: str = "updated",
        limit: int | None = None,
        offset: int = 0,
    ) -> Page[NotebookSummary]: ...

    async def update(
        self,
        owner: str,
        notebook_id: str,
        *,
        title: str | None = None,
        tags: Sequence[str] | None = None,
        metadata: Mapping[str, object] | None = None,
        expected_revision: int | None = None,
    ) -> NotebookSummary: ...

    async def delete(self, owner: str, notebook_id: str) -> None: ...

    async def erase_owner(self, owner: str) -> int:
        """Delete everything one owner has (their account was deleted); returns how many
        notebooks went."""
        ...

    async def duplicate(
        self, owner: str, notebook_id: str, *, title: str | None = None
    ) -> Notebook: ...

    async def add_cell(
        self,
        owner: str,
        notebook_id: str,
        draft: CellDraft,
        *,
        index: int | None = None,
        expected_revision: int | None = None,
    ) -> Change: ...

    async def add_cells(
        self,
        owner: str,
        notebook_id: str,
        drafts: Sequence[CellDraft],
        *,
        index: int | None = None,
        expected_revision: int | None = None,
    ) -> Insertion:
        """Add several cells in one all-or-nothing step: they land next to each other, in the
        order given, and the notebook's revision goes up once."""
        ...

    async def update_cell(
        self,
        owner: str,
        notebook_id: str,
        cell_id: str,
        patch: CellPatch,
        *,
        expected_revision: int | None = None,
    ) -> Change: ...

    async def delete_cell(
        self, owner: str, notebook_id: str, cell_id: str, *, expected_revision: int | None = None
    ) -> Change: ...

    async def move_cell(
        self,
        owner: str,
        notebook_id: str,
        cell_id: str,
        index: int,
        *,
        expected_revision: int | None = None,
    ) -> Change: ...

    async def run_cell(
        self,
        owner: str,
        notebook_id: str,
        cell_id: str,
        *,
        timeout: float | None = None,
        bash: bool = True,
    ) -> CellRun:
        """``bash=False`` refuses bash cells (``RunnerDisabledError``): the caller may not."""
        ...

    def stream_cell(
        self,
        owner: str,
        notebook_id: str,
        cell_id: str,
        *,
        timeout: float | None = None,
        bash: bool = True,
    ) -> AsyncIterator[NotebookEvent]:
        """``run_cell``, reported as it happens (``CellStarted``, ``CellOutput``..., then
        ``CellFinished``). Refusals are raised before the first event. Closing the iterator
        early cancels the run and saves nothing."""
        ...

    def stream_notebook(
        self,
        owner: str,
        notebook_id: str,
        *,
        cells: Sequence[str] | None = None,
        stop_on_error: bool = True,
        timeout: float | None = None,
        bash: bool = True,
    ) -> AsyncIterator[NotebookEvent]:
        """Run the notebook's code cells in order (or just ``cells``, still in notebook order),
        reporting each as ``stream_cell`` does, then a final ``RunDone``."""
        ...

    async def clear_outputs(
        self, owner: str, notebook_id: str, cell_id: str | None = None
    ) -> int: ...

    async def export(self, owner: str, notebook_id: str, format: str = "ipynb") -> ExportedFile: ...

    async def import_notebook(
        self,
        owner: str,
        content: str,
        *,
        format: str | None = None,
        filename: str | None = None,
        title: str | None = None,
    ) -> tuple[Notebook, tuple[str, ...]]:
        """Returns the new notebook and any warnings from the import."""
        ...

    async def tags(self, owner: str) -> tuple[TagCount, ...]: ...

    async def search(
        self,
        owner: str,
        query: str = "",
        *,
        tag: str | None = None,
        kind: str | None = None,
        limit: int | None = None,
    ) -> tuple[SearchHit, ...]: ...

    def formats(self) -> tuple[FormatInfo, ...]: ...
