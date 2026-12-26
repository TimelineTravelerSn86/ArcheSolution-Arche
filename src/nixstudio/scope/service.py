"""Composing the program a cell stands for.

A cell that starts with a binding (``name = ...;`` or ``inherit``) is a set of definitions. No
Nix expression can start that way, so the two kinds cannot be confused. The definitions of the
cells above become nested ``let`` blocks around the cell being run: the nearest one wins, and
nothing below a cell can change what it means.

A lock is a comment ``# nixpkgs: <commit>`` among the comments that open a cell. Only there is
it read, so the same text inside a Nix string is never mistaken for one.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from nixstudio.scope.errors import LockError
from nixstudio.scope.models import Program, Segment, Source
from nixstudio.scope.properties import ScopeConfig

# Possessive and atomic on purpose: a long "#####" separator must not make matching backtrack.
_SKIP = r"(?>\s+|#[^\n]*+|/\*.*?\*/)*+"
_NAME = r"[A-Za-z_][A-Za-z0-9_'-]*+"
_OPENING = re.compile(_SKIP, re.DOTALL)
_BINDING = re.compile(
    rf"{_SKIP}(?:inherit(?![A-Za-z0-9_'-])|{_NAME}(?:{_SKIP}\.{_SKIP}{_NAME})*+{_SKIP}=(?!=))",
    re.DOTALL,
)
_LOCK = re.compile(r"^[ \t]*#[ \t]*nixpkgs:[ \t]*(\S+)[ \t\r]*$", re.MULTILINE)
_COMMIT = re.compile(r"[0-9a-f]{40}")


def defines(code: str) -> bool:
    """Is this cell a set of definitions? A cell of comments alone defines nothing, and counts."""
    return bool(_BINDING.match(code)) or _opening(code) == len(code)


def _opening(code: str) -> int:
    """Where the first thing that is not a comment or a space begins."""
    found = _OPENING.match(code)
    return found.end() if found else 0


def _commit(sources: Sequence[Source]) -> str:
    """The commit the notebook locks, or nothing."""
    chosen: tuple[str, int] | None = None
    for source in sources:
        for value in _LOCK.findall(source.code[: _opening(source.code)]):
            if not _COMMIT.fullmatch(value):
                raise LockError(
                    f"cell {source.number}: {value!r} does not lock nixpkgs, give a commit of "
                    "40 characters (a branch moves; this prints where it is now: "
                    "git ls-remote https://github.com/NixOS/nixpkgs <branch>)"
                )
            if chosen is not None and chosen[0] != value:
                raise LockError(
                    f"cells {chosen[1]} and {source.number} lock different commits of nixpkgs; "
                    "a notebook has one"
                )
            chosen = (value, source.number)
    return chosen[0] if chosen else ""


class ScopeService:
    def __init__(self, config: ScopeConfig) -> None:
        self._config = config

    @property
    def enabled(self) -> bool:
        return self._config.enabled

    def compose(self, sources: Sequence[Source], target: int) -> Program:
        cell = next(source for source in sources if source.number == target)
        if not self.enabled:
            return Program(cell.code)
        commit = _commit(sources)
        url = self._config.nixpkgs_url.replace("{rev}", commit) if commit else ""
        above = [
            source for source in sources if source.number < target and _BINDING.match(source.code)
        ]
        is_definitions = defines(cell.code)
        if not above and not is_definitions:
            return Program(cell.code, url)

        lines: list[str] = []
        segments: list[Segment] = []

        def put(source: Source) -> None:
            own = source.code.split("\n")
            segments.append(Segment(source.number, len(lines) + 1, len(own)))
            lines.extend(own)

        # everything added sits on its own line, so a trailing comment cannot swallow it
        for source in above:
            lines.append("let")
            put(source)
            lines.append("in")
        if is_definitions:
            lines.append("builtins.attrNames (rec {")
            put(cell)
            lines.append("})")
        else:
            put(cell)
        return Program("\n".join(lines), url, is_definitions, tuple(segments))
