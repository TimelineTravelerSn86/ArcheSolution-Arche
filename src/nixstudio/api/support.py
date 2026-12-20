"""Small framework-free helpers for the notebook routes: response shaping and file headers."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

from nixstudio.closure import Analysis, Weights
from nixstudio.notebooks import CellRun, Change, Notebook, Page


def page_dict(page: Page[Any]) -> dict[str, Any]:
    """A page of anything with ``to_dict()`` (notebook summaries, catalog entries...)."""
    return {
        "items": [item.to_dict() for item in page.items],
        "total": page.total,
        "limit": page.limit,
        "offset": page.offset,
    }


def change_dict(change: Change) -> dict[str, Any]:
    return {
        "revision": change.revision,
        "updated_at": change.updated_at,
        "cell": change.cell.to_dict() if change.cell else None,
    }


def run_dict(run: CellRun) -> dict[str, Any]:
    return {"cell": run.cell.to_dict(), "execution": run.execution.to_dict(), "stored": run.stored}


def import_dict(notebook: Notebook, warnings: tuple[str, ...]) -> dict[str, Any]:
    return {"notebook": notebook.to_dict(), "warnings": list(warnings)}


def content_disposition(filename: str) -> str:
    """An attachment header that survives non-ASCII names (RFC 6266 / 5987)."""
    plain = re.sub(r"[^A-Za-z0-9._-]+", "_", filename).strip("_") or "notebook"
    return f"attachment; filename=\"{plain}\"; filename*=UTF-8''{quote(filename, safe='')}"


def _edges(analysis: Analysis, which: str) -> list[list[str]]:
    if which == "none":
        return []
    return [list(pair) for pair in analysis.edges(reduced=which == "reduced")]


def analysis_dict(analysis: Analysis, weights: Weights, edges: str = "reduced") -> dict[str, Any]:
    """An analysed closure as the API sends it: nodes in layer order, the links asked for,
    the layers, and where the bytes are."""
    packages = analysis.closure.packages
    ordered = [pid for layer in analysis.layers for pid in layer]
    return {
        "id": analysis.id,
        "roots": list(analysis.roots),
        "complete": not any(packages[pid].missing for pid in ordered),
        "path_count": len(analysis),
        "edge_count": analysis.edge_count,
        "total_size": analysis.total_size,
        "warnings": list(analysis.closure.warnings),
        "nodes": [analysis.node(pid).to_dict() for pid in ordered],
        "edges": _edges(analysis, edges),
        "layers": [list(layer) for layer in analysis.layers],
        "weights": weights.to_dict(),
    }
