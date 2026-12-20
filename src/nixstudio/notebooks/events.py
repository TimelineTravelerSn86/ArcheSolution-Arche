"""What a streamed run of one cell, or of a whole notebook, reports.

For one cell: ``CellStarted``, ``CellOutput`` chunks, ``CellFinished`` (with the saved cell).
For a notebook, the same for each cell in turn, ``CellSkipped`` for cells not run, and a last
``RunDone`` with the totals. Each has a ``name`` and ``to_dict()``, like the runner's events.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, ClassVar

from nixstudio.notebooks.models import CellRun


@dataclass(frozen=True, slots=True)
class CellStarted:
    name: ClassVar[str] = "started"
    cell_id: str
    runner: str

    def to_dict(self) -> dict[str, Any]:
        return {"cell_id": self.cell_id, "runner": self.runner}


@dataclass(frozen=True, slots=True)
class CellOutput:
    name: ClassVar[str] = "output"
    cell_id: str
    stream: str
    text: str

    def to_dict(self) -> dict[str, Any]:
        return {"cell_id": self.cell_id, "stream": self.stream, "text": self.text}


@dataclass(frozen=True, slots=True)
class CellFinished:
    name: ClassVar[str] = "finished"
    run: CellRun

    @property
    def cell_id(self) -> str:
        return self.run.cell.id

    def to_dict(self) -> dict[str, Any]:
        return {
            "cell_id": self.cell_id,
            "stored": self.run.stored,
            "cell": self.run.cell.to_dict(),
            "execution": self.run.execution.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class CellSkipped:
    name: ClassVar[str] = "skipped"
    cell_id: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {"cell_id": self.cell_id, "reason": self.reason}


@dataclass(frozen=True, slots=True)
class RunDone:
    """The last event of a notebook run. ``stopped`` is true when a failure made it skip cells."""

    name: ClassVar[str] = "done"
    ran: int
    failed: int
    skipped: int
    stopped: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "ran": self.ran,
            "failed": self.failed,
            "skipped": self.skipped,
            "stopped": self.stopped,
        }


NotebookEvent = CellStarted | CellOutput | CellFinished | CellSkipped | RunDone
