"""Plain data of nixstudio.scope."""

from __future__ import annotations

import re
from dataclasses import dataclass

_POSITION = re.compile(r"«string»:(\d+):(\d+)")
_EXCERPT = re.compile(r"^( *)(\d+)(\|.*)$")


@dataclass(frozen=True, slots=True)
class Source:
    """One Nix cell as the notebook holds it; ``number`` is its place in the notebook, from 1."""

    number: int
    code: str


@dataclass(frozen=True, slots=True)
class Segment:
    """The lines of a composed program that are one cell's own."""

    number: int
    first: int  # line of the program, from 1
    count: int


@dataclass(frozen=True, slots=True)
class Program:
    """What Nix is actually asked to evaluate for one cell."""

    code: str
    nixpkgs: str = ""  # where <nixpkgs> resolves to; empty when the notebook does not lock it
    defines: bool = False  # the cell is a set of definitions, and evaluates to their names
    segments: tuple[Segment, ...] = ()  # empty when ``code`` is the cell exactly as written

    def relabel(self, errors: str) -> str:
        """Nix's messages, with positions in the composed program turned back into positions
        in cells. Lines this module added to the program are left out of the excerpts."""
        if not self.segments:
            return errors
        shown: list[str] = []
        cell: Segment | None = None  # whose excerpt we are inside
        for line in errors.split("\n"):
            if at := _POSITION.search(line):
                row = int(at[1])
                # a position on an added line belongs to the cell that ends just before it
                cell = next((s for s in reversed(self.segments) if s.first <= row), None)
                if cell is not None:
                    where = f"«cell {cell.number}»:{row - cell.first + 1}:{at[2]}"
                    line = line[: at.start()] + where + line[at.end() :]
            elif cell is not None and (excerpt := _EXCERPT.match(line)):
                row = int(excerpt[2])
                if not cell.first <= row < cell.first + cell.count:
                    continue
                width = len(excerpt[1]) + len(excerpt[2])
                line = str(row - cell.first + 1).rjust(width) + excerpt[3]
            elif line.strip() and not line.lstrip().startswith("|"):
                cell = None  # the excerpt is over (the caret line starts with "|")
            shown.append(line)
        return "\n".join(shown)
