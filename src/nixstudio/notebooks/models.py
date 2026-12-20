"""Plain data of the notebooks module. No framework types, no storage details."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any

from nixstudio.runner import EvalMode, Execution

#: How a notebook list may be sorted.
LIST_ORDERS = ("updated", "created", "title")


class CellType(StrEnum):
    MARKDOWN = "markdown"
    NIX = "nix"
    BASH = "bash"

    @property
    def runnable(self) -> bool:
        return self is not CellType.MARKDOWN


@dataclass(frozen=True, slots=True)
class Output:
    """One captured stream of a run, shaped like an nbformat ``stream`` output."""

    stream: str  # "stdout" or "stderr"
    text: str


@dataclass(frozen=True, slots=True)
class LastRun:
    """The telemetry of a cell's most recent run."""

    runner: str
    command: str
    exit_code: int | None
    duration_ms: float
    timed_out: bool
    truncated: bool
    ran_at: float

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out

    @classmethod
    def from_execution(cls, execution: Execution, ran_at: float) -> LastRun:
        return cls(
            execution.runner,
            execution.command,
            execution.exit_code,
            execution.duration_ms,
            execution.timed_out,
            execution.truncated,
            ran_at,
        )

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "ok": self.ok}


@dataclass(frozen=True, slots=True)
class Cell:
    id: str
    kind: CellType
    source: str
    mode: EvalMode = EvalMode.EVAL
    json_output: bool = False
    execution_count: int | None = None
    outputs: tuple[Output, ...] = ()
    last_run: LastRun | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": str(self.kind),
            "source": self.source,
            "mode": str(self.mode),
            "json_output": self.json_output,
            "execution_count": self.execution_count,
            "outputs": [{"stream": o.stream, "text": o.text} for o in self.outputs],
            "last_run": self.last_run.to_dict() if self.last_run else None,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True, slots=True)
class NotebookSummary:
    """What a list shows: no cells."""

    id: str
    title: str
    tags: tuple[str, ...]
    cell_count: int
    created_at: float
    updated_at: float
    revision: int

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "tags": list(self.tags)}


@dataclass(frozen=True, slots=True)
class NotebookHeader:
    """A notebook without its cells: what edits need to authorise and version a change."""

    id: str
    owner: str
    title: str
    tags: tuple[str, ...]
    metadata: Mapping[str, Any]
    revision: int
    execution_counter: int
    created_at: float
    updated_at: float
    cell_count: int

    def summary(self) -> NotebookSummary:
        return NotebookSummary(
            self.id,
            self.title,
            self.tags,
            self.cell_count,
            self.created_at,
            self.updated_at,
            self.revision,
        )


@dataclass(frozen=True, slots=True)
class Notebook:
    id: str
    owner: str
    title: str
    cells: tuple[Cell, ...]
    tags: tuple[str, ...]
    metadata: Mapping[str, Any]
    revision: int
    execution_counter: int
    created_at: float
    updated_at: float

    @property
    def header(self) -> NotebookHeader:
        return NotebookHeader(
            self.id,
            self.owner,
            self.title,
            self.tags,
            self.metadata,
            self.revision,
            self.execution_counter,
            self.created_at,
            self.updated_at,
            len(self.cells),
        )

    def summary(self) -> NotebookSummary:
        return self.header.summary()

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "tags": list(self.tags),
            "metadata": dict(self.metadata),
            "revision": self.revision,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "cells": [cell.to_dict() for cell in self.cells],
        }


# -- inputs ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class CellDraft:
    """A cell to be created. Imports may carry outputs and an id; ``None`` ids are generated."""

    kind: CellType = CellType.NIX
    source: str = ""
    mode: EvalMode = EvalMode.EVAL
    json_output: bool = False
    metadata: Mapping[str, Any] = field(default_factory=dict)
    id: str | None = None
    execution_count: int | None = None
    outputs: tuple[Output, ...] = ()
    last_run: LastRun | None = None


@dataclass(frozen=True, slots=True)
class NotebookDraft:
    """A notebook to be created, as the formats produce it. Nothing here is validated yet."""

    title: str | None = None
    cells: tuple[CellDraft, ...] = ()
    tags: tuple[str, ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CellPatch:
    """Fields to change on a cell; ``None`` leaves a field alone."""

    kind: CellType | None = None
    source: str | None = None
    mode: EvalMode | None = None
    json_output: bool | None = None
    metadata: Mapping[str, Any] | None = None


# -- results --------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Change:
    """The outcome of an edit: the notebook's new revision, and the cell involved if any."""

    revision: int
    updated_at: float
    cell: Cell | None = None


@dataclass(frozen=True, slots=True)
class Insertion:
    """The outcome of adding several cells at once: one new revision for the whole batch."""

    revision: int
    updated_at: float
    cells: tuple[Cell, ...]


@dataclass(frozen=True, slots=True)
class CellRun:
    """A cell run. ``stored`` is False when the output was not saved with the notebook:
    storing is switched off, or the cell was edited or deleted while it ran."""

    cell: Cell
    execution: Execution
    stored: bool


@dataclass(frozen=True, slots=True)
class Page[T]:
    items: tuple[T, ...]
    total: int
    limit: int
    offset: int


@dataclass(frozen=True, slots=True)
class TagCount:
    tag: str
    count: int


@dataclass(frozen=True, slots=True)
class SearchHit:
    """One place a search matched: a title, a tag (``cell_id`` is None) or a cell."""

    notebook_id: str
    notebook_title: str
    match: str  # "title", "tag" or "cell"
    cell_id: str | None = None
    cell_index: int | None = None
    kind: CellType | None = None
    line: int | None = None
    snippet: str = ""

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["kind"] = str(self.kind) if self.kind else None
        return data


@dataclass(frozen=True, slots=True)
class ExportedFile:
    filename: str
    media_type: str
    content: str


@dataclass(frozen=True, slots=True)
class FormatInfo:
    name: str
    extension: str
    media_type: str
    description: str


@dataclass(frozen=True, slots=True)
class NotebooksStats:
    notebooks: int
    cells: int
