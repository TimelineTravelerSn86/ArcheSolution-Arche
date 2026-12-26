"""Definitions shared by the Nix cells of a notebook, and the notebook's nixpkgs pin."""

from __future__ import annotations

import re
from collections.abc import Iterable

# A cell that starts with ``name =`` or ``inherit`` defines names. Neither can start an
# expression, so the two kinds of cell cannot be confused.
_COMMENTS = re.compile(r"/\*.*?\*/|#[^\n]*", re.S)
_DEFINES = re.compile(r"\s*(inherit\b|[A-Za-z_][\w'-]*(\.[A-Za-z_][\w'-]*)*\s*=(?!=))")
_PIN = re.compile(r"^#\s*nixpkgs:\s*\S+[ \t]*$", re.M)


def defines(source: str) -> bool:
    return bool(_DEFINES.match(_COMMENTS.sub(" ", source)))


def _closed(source: str) -> str:
    return source if _COMMENTS.sub(" ", source).rstrip().endswith(";") else f"{source}\n;"


def compose(source: str, sources: Iterable[str]) -> str:
    """What to evaluate for one cell: every definition in the notebook is in scope.

    ``let`` does not care about order, so the result never depends on what ran before.
    """
    cells = list(sources)
    shared = [_closed(cell) for cell in cells if defines(cell)]
    pin = next((found[0] for cell in cells if (found := _PIN.search(cell))), None)
    if shared:
        own = defines(source)
        body = f"builtins.attrNames (rec {{\n{_closed(source)}\n}})" if own else f"(\n{source}\n)"
        source = "let\n" + "\n".join(shared) + "\nin\n" + body
    if pin:  # one lock for the whole notebook, at the top
        source = f"{pin}\n{_PIN.sub('', source)}"
    return source
