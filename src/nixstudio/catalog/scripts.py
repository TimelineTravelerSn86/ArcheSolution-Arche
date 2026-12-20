"""What the catalog teaches the simulated runner.

The simulated runner answers from a table of prepared examples. Every evaluation cell of an
entry that carries an ``expected`` output becomes one more row, so the examples work in a
notebook with no Nix installed. (Cells that instantiate a derivation need no row: the
simulated runner already answers those with a stand-in ``.drv`` path.)
"""

from __future__ import annotations

from collections.abc import Iterable

from nixstudio.catalog.builtin import ENTRIES
from nixstudio.catalog.models import Entry
from nixstudio.runner import CellKind, EvalMode, Scripts, normalise


def scripts_for(entries: Iterable[Entry]) -> Scripts:
    """``{(kind, normalised code): (stdout, stderr, exit code)}`` for the given entries."""
    found: dict[tuple[CellKind, str], tuple[str, str, int]] = {}
    for entry in entries:
        for cell in entry.cells:
            if cell.expected is None or cell.json_output or cell.mode is not EvalMode.EVAL:
                continue
            found[(CellKind.NIX, normalise(cell.source))] = (cell.expected, "", 0)
    return found


def curated_scripts() -> Scripts:
    """The simulated-runner answers of the built-in entries, for ``RunnerApi(scripts=...)``."""
    return scripts_for(ENTRIES)
