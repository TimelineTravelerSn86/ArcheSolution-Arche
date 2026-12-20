"""Showing how two strings differ: word by word for short values, line by line for long ones.

Both produce ``Op`` lists the interface can colour (``equal``, ``insert``, ``delete``). Store-path
hashes change whenever anything underneath them does, so ``only_hashes`` tells a change that is
nothing but new hashes (noise) from a real one.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from typing import Any

_HASH = re.compile(r"(?<=/)[0-9a-df-np-sv-z]{32}(?=-)")
_TOKENS = re.compile(r"\S+|\s+")


def normalize_hashes(text: str) -> str:
    """``/nix/store/<hash>-x`` -> ``/nix/store/#-x``: what a value looks like with every store
    path's hash blanked."""
    return _HASH.sub("#", text)


@dataclass(frozen=True, slots=True)
class Op:
    kind: str  # "equal", "insert" or "delete"
    text: str

    def to_dict(self) -> dict[str, Any]:
        return {"op": self.kind, "text": self.text}


@dataclass(frozen=True, slots=True)
class Hunk:
    """A run of changed lines with their context. Line numbers are 1-based."""

    a_start: int
    b_start: int
    ops: tuple[Op, ...]  # one op per line

    def to_dict(self) -> dict[str, Any]:
        return {
            "a_start": self.a_start,
            "b_start": self.b_start,
            "lines": [op.to_dict() for op in self.ops],
        }


@dataclass(frozen=True, slots=True)
class ValueDiff:
    style: str  # "tokens" (ops) or "lines" (hunks)
    ops: tuple[Op, ...] = ()
    hunks: tuple[Hunk, ...] = ()
    only_hashes: bool = False
    truncated: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "style": self.style,
            "ops": [op.to_dict() for op in self.ops],
            "hunks": [hunk.to_dict() for hunk in self.hunks],
            "only_hashes": self.only_hashes,
            "truncated": self.truncated,
        }


def diff_value(a: str, b: str, *, context: int = 3, max_chars: int = 20_000) -> ValueDiff:
    """How ``b`` differs from ``a``. A value containing a newline is compared by lines."""
    cut = len(a) > max_chars or len(b) > max_chars
    left, right = a[:max_chars], b[:max_chars]
    only_hashes = a != b and normalize_hashes(a) == normalize_hashes(b)
    if "\n" in left or "\n" in right:
        return ValueDiff(
            "lines",
            hunks=_hunks(left, right, context),
            only_hashes=only_hashes,
            truncated=cut,
        )
    return ValueDiff("tokens", ops=_token_ops(left, right), only_hashes=only_hashes, truncated=cut)


def _token_ops(a: str, b: str) -> tuple[Op, ...]:
    left, right = _TOKENS.findall(a), _TOKENS.findall(b)
    matcher = difflib.SequenceMatcher(None, left, right, autojunk=False)
    ops: list[Op] = []

    def add(kind: str, pieces: list[str]) -> None:
        text = "".join(pieces)
        if not text:
            return
        if ops and ops[-1].kind == kind:
            ops[-1] = Op(kind, ops[-1].text + text)
        else:
            ops.append(Op(kind, text))

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            add("equal", left[i1:i2])
        else:
            add("delete", left[i1:i2])
            add("insert", right[j1:j2])
    return tuple(ops)


def _hunks(a: str, b: str, context: int) -> tuple[Hunk, ...]:
    left, right = a.split("\n"), b.split("\n")
    matcher = difflib.SequenceMatcher(None, left, right, autojunk=False)
    hunks: list[Hunk] = []
    for group in matcher.get_grouped_opcodes(context):
        ops: list[Op] = []
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                ops += [Op("equal", line) for line in left[i1:i2]]
            else:
                ops += [Op("delete", line) for line in left[i1:i2]]
                ops += [Op("insert", line) for line in right[j1:j2]]
        hunks.append(Hunk(group[0][1] + 1, group[0][3] + 1, tuple(ops)))
    return tuple(hunks)
