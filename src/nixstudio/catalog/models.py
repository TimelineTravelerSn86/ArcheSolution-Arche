"""Plain data of the catalog module: curated entries and what injecting one produces."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from nixstudio.notebooks import Cell, CellType
from nixstudio.runner import EvalMode


class Level(StrEnum):
    BEGINNER = "beginner"
    INTERMEDIATE = "intermediate"
    ADVANCED = "advanced"

    @property
    def rank(self) -> int:
        return tuple(Level).index(self)


class Needs(StrEnum):
    """What an entry needs from the machine that runs it."""

    PURE = "pure"  # only Nix itself: works even where reading files is restricted
    NIXPKGS = "nixpkgs"  # imports <nixpkgs>: needs it on the Nix search path


@dataclass(frozen=True, slots=True)
class EntryCell:
    """One cell of an entry. ``expected`` is what real Nix prints for a deterministic
    evaluation; it is documentation for the learner and also lets the simulated runner answer."""

    kind: CellType
    source: str
    mode: EvalMode = EvalMode.EVAL
    json_output: bool = False
    expected: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": str(self.kind),
            "source": self.source,
            "mode": str(self.mode),
            "json_output": self.json_output,
            "expected": self.expected,
        }


@dataclass(frozen=True, slots=True)
class EntrySummary:
    """What a list shows: no cell text."""

    id: str
    title: str
    summary: str
    level: Level
    needs: Needs
    tags: tuple[str, ...]
    cell_count: int
    runnable_count: int
    has_closure: bool
    has_diff: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "summary": self.summary,
            "level": str(self.level),
            "needs": str(self.needs),
            "tags": list(self.tags),
            "cell_count": self.cell_count,
            "runnable_count": self.runnable_count,
            "has_closure": self.has_closure,
            "has_diff": self.has_diff,
        }


@dataclass(frozen=True, slots=True)
class Entry:
    """A curated, self-contained example: explanation and runnable cells that go together.

    ``closure`` is a ``path`` the closure routes accept (``sample:hello``) and ``diff`` a pair
    of them for the diff routes, so an entry can lead straight into the visual tools."""

    id: str
    title: str
    summary: str
    level: Level
    needs: Needs
    tags: tuple[str, ...]
    cells: tuple[EntryCell, ...]
    closure: str | None = None
    diff: tuple[str, str] | None = None
    related: tuple[str, ...] = field(default=())

    @property
    def runnable_count(self) -> int:
        return sum(1 for cell in self.cells if cell.kind.runnable)

    def overview(self) -> EntrySummary:
        return EntrySummary(
            self.id,
            self.title,
            self.summary,
            self.level,
            self.needs,
            self.tags,
            len(self.cells),
            self.runnable_count,
            self.closure is not None,
            self.diff is not None,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            **self.overview().to_dict(),
            "cells": [cell.to_dict() for cell in self.cells],
            "closure": self.closure,
            "diff": list(self.diff) if self.diff else None,
            "related": list(self.related),
        }


@dataclass(frozen=True, slots=True)
class Injection:
    """The result of putting an entry into a notebook. ``created`` is true when a new notebook
    was made for it; ``revision`` is the notebook's revision afterwards."""

    entry: str
    created: bool
    notebook_id: str
    revision: int
    cells: tuple[Cell, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "entry": self.entry,
            "created": self.created,
            "notebook_id": self.notebook_id,
            "revision": self.revision,
            "cells": [cell.to_dict() for cell in self.cells],
        }


@dataclass(frozen=True, slots=True)
class CatalogStatus:
    entries: int
    tags: int
    sources: tuple[str, ...]
    can_inject: bool
    simulated_answers: int  # evaluations the simulated runner can answer thanks to the catalog

    def to_dict(self) -> dict[str, Any]:
        return {
            "entries": self.entries,
            "tags": self.tags,
            "sources": list(self.sources),
            "can_inject": self.can_inject,
            "simulated_answers": self.simulated_answers,
        }
