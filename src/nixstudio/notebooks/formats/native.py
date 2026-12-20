"""Nix Studio's own JSON: every field of a notebook, so a round trip loses nothing."""

from __future__ import annotations

import json
from typing import Any

from nixstudio.notebooks.errors import ImportFormatError
from nixstudio.notebooks.formats.common import (
    cell_type_of,
    eval_mode_of,
    json_object,
    last_run_from,
    outputs_from,
)
from nixstudio.notebooks.models import CellDraft, Notebook, NotebookDraft

MARKER = "nixstudio.notebook"
VERSION = 1


class NativeFormat:
    name = "json"
    extension = ".json"
    media_type = "application/json"
    description = "Nix Studio JSON: lossless, including outputs and run telemetry."

    def dumps(self, notebook: Notebook) -> str:
        document: dict[str, Any] = {
            "format": MARKER,
            "version": VERSION,
            "title": notebook.title,
            "tags": list(notebook.tags),
            "metadata": dict(notebook.metadata),
            "created_at": notebook.created_at,
            "updated_at": notebook.updated_at,
            "cells": [
                {
                    "id": cell.id,
                    "kind": str(cell.kind),
                    "source": cell.source,
                    "mode": str(cell.mode),
                    "json_output": cell.json_output,
                    "execution_count": cell.execution_count,
                    "outputs": [{"stream": o.stream, "text": o.text} for o in cell.outputs],
                    "last_run": cell.last_run.to_dict() if cell.last_run else None,
                    "metadata": dict(cell.metadata),
                }
                for cell in notebook.cells
            ],
        }
        return json.dumps(document, indent=2, ensure_ascii=False) + "\n"

    def sniff(self, text: str) -> bool:
        document = json_object(text)
        return document is not None and document.get("format") == MARKER

    def loads(self, text: str) -> NotebookDraft:
        document = _parse(text)
        if not isinstance(document, dict) or document.get("format") != MARKER:
            raise ImportFormatError("not a Nix Studio notebook (the 'format' marker is missing)")
        version = document.get("version")
        if not isinstance(version, int) or version > VERSION:
            raise ImportFormatError(
                f"this notebook has version {version!r}; this server understands up to {VERSION}"
            )
        raw_cells = document.get("cells")
        if not isinstance(raw_cells, list):
            raise ImportFormatError("'cells' must be a list")
        cells = []
        for index, raw in enumerate(raw_cells):
            if not isinstance(raw, dict):
                raise ImportFormatError(f"cell {index} is not an object")
            kind = cell_type_of(raw.get("kind"), where=f"cell {index}")
            cells.append(
                CellDraft(
                    kind=kind,
                    source=_text(raw.get("source", ""), f"cell {index} source"),
                    mode=eval_mode_of(raw.get("mode")),
                    json_output=raw.get("json_output") is True,
                    metadata=_mapping(raw.get("metadata"), f"cell {index} metadata"),
                    id=raw.get("id") if isinstance(raw.get("id"), str) else None,
                    execution_count=_count(raw.get("execution_count")),
                    outputs=outputs_from(raw.get("outputs")) if kind.runnable else (),
                    last_run=last_run_from(raw.get("last_run")) if kind.runnable else None,
                )
            )
        tags = document.get("tags", [])
        if not isinstance(tags, list):
            raise ImportFormatError("'tags' must be a list")
        title = document.get("title")
        return NotebookDraft(
            title=title if isinstance(title, str) else None,
            cells=tuple(cells),
            tags=tuple(str(tag) for tag in tags),
            metadata=_mapping(document.get("metadata"), "metadata"),
        )


def _parse(text: str) -> object:
    try:
        return json.loads(text)
    except ValueError as exc:
        raise ImportFormatError(f"not valid JSON: {exc}") from exc


def _text(value: object, where: str) -> str:
    if not isinstance(value, str):
        raise ImportFormatError(f"{where} must be text")
    return value


def _mapping(value: object, where: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ImportFormatError(f"{where} must be an object")
    return value


def _count(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None
