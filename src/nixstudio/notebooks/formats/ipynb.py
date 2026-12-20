"""Jupyter notebooks (nbformat 4): the portable format.

Nix and bash cells are ``code`` cells whose ``metadata.nixstudio`` says which they are, so the
file opens in Jupyter and comes back unchanged. On the way in, a ``%%bash`` or ``%%nix`` first
line is understood too, and the notebook's kernel language decides for cells that say nothing.
Code in any other language (a Python notebook, say) is kept as a fenced block in a markdown
cell, with a warning, rather than being mislabelled as Nix. Only text outputs are kept.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

from nixstudio.notebooks.errors import ImportFormatError
from nixstudio.notebooks.formats.common import (
    join_lines,
    json_object,
    last_run_from,
    plain,
    split_lines,
)
from nixstudio.notebooks.models import Cell, CellDraft, CellType, Notebook, NotebookDraft, Output
from nixstudio.runner import EvalMode

NBFORMAT = 4
NBFORMAT_MINOR = 5
_MAGIC = re.compile(r"%%(nix|bash|sh)[ \t]*(?:\n|$)")
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_LANGUAGES = {
    "nix": CellType.NIX,
    "bash": CellType.BASH,
    "sh": CellType.BASH,
    "shell": CellType.BASH,
}


class IpynbFormat:
    name = "ipynb"
    extension = ".ipynb"
    media_type = "application/x-ipynb+json"
    description = "Jupyter notebook (nbformat 4): opens in Jupyter, VS Code and GitHub."

    def dumps(self, notebook: Notebook) -> str:
        metadata: dict[str, Any] = dict(notebook.metadata)
        metadata.setdefault("kernelspec", {"name": "nix", "display_name": "Nix", "language": "nix"})
        metadata.setdefault(
            "language_info", {"name": "nix", "file_extension": ".nix", "mimetype": "text/x-nix"}
        )
        metadata["nixstudio"] = {"title": notebook.title, "tags": list(notebook.tags), "version": 1}
        document = {
            "nbformat": NBFORMAT,
            "nbformat_minor": NBFORMAT_MINOR,
            "metadata": metadata,
            "cells": [_dump_cell(cell) for cell in notebook.cells],
        }
        return json.dumps(document, indent=1, ensure_ascii=False, sort_keys=True) + "\n"

    def sniff(self, text: str) -> bool:
        document = json_object(text)
        return document is not None and "nbformat" in document and "cells" in document

    def loads(self, text: str) -> NotebookDraft:
        document = _parse(text)
        if not isinstance(document, dict):
            raise ImportFormatError("not a notebook: the top level must be an object")
        version = document.get("nbformat")
        if version != NBFORMAT:
            raise ImportFormatError(
                f"nbformat {version!r} is not supported (only {NBFORMAT}); "
                "upgrade the file with `jupyter nbconvert --to notebook`"
            )
        raw_cells = document.get("cells")
        if not isinstance(raw_cells, list):
            raise ImportFormatError("'cells' must be a list")
        metadata = document.get("metadata")
        metadata = dict(metadata) if isinstance(metadata, dict) else {}
        own = metadata.pop("nixstudio", None)
        own = own if isinstance(own, dict) else {}
        default_kind, language = _notebook_language(metadata)

        notes = _Notes()
        cells = [
            _load_cell(index, raw, default_kind, language, notes)
            for index, raw in enumerate(raw_cells)
        ]
        title = own.get("title")
        tags = own.get("tags")
        return NotebookDraft(
            title=title if isinstance(title, str) else None,
            cells=tuple(cells),
            tags=tuple(str(t) for t in tags) if isinstance(tags, list) else (),
            metadata=metadata,
            warnings=notes.messages(),
        )


class _Notes:
    """Counts the lossy conversions so the user gets one warning per kind, not one per cell."""

    def __init__(self) -> None:
        self.foreign: dict[str, int] = {}
        self.raw = 0
        self.dropped_outputs = 0

    def messages(self) -> tuple[str, ...]:
        found = [
            f"{count} {language or 'unlabelled'} code cell(s) were kept as markdown code blocks"
            for language, count in self.foreign.items()
        ]
        if self.raw:
            found.append(f"{self.raw} raw cell(s) were imported as markdown")
        if self.dropped_outputs:
            found.append(f"{self.dropped_outputs} non-text output(s) were dropped")
        return tuple(found)


def _parse(text: str) -> object:
    try:
        return json.loads(text)
    except ValueError as exc:
        raise ImportFormatError(f"not valid JSON: {exc}") from exc


def _notebook_language(metadata: Mapping[str, Any]) -> tuple[CellType | None, str]:
    """The kind cells default to, and the language name (for a fenced block if foreign)."""
    spec, info = metadata.get("kernelspec"), metadata.get("language_info")
    name = ""
    for source in (spec, info):
        if isinstance(source, dict):
            value = source.get("language") or source.get("name")
            if isinstance(value, str) and value:
                name = value.lower()
                break
    if not name:
        return CellType.NIX, ""
    return _LANGUAGES.get(name), name


def _dump_cell(cell: Cell) -> dict[str, Any]:
    metadata = dict(cell.metadata)
    if cell.kind is CellType.MARKDOWN:
        return {
            "cell_type": "markdown",
            "id": cell.id,
            "metadata": metadata,
            "source": split_lines(cell.source),
        }
    own: dict[str, Any] = {
        "kind": str(cell.kind),
        "mode": str(cell.mode),
        "json_output": cell.json_output,
    }
    if cell.last_run is not None:
        own["last_run"] = cell.last_run.to_dict()
    metadata["nixstudio"] = own
    return {
        "cell_type": "code",
        "id": cell.id,
        "metadata": metadata,
        "execution_count": cell.execution_count,
        "outputs": [
            {"output_type": "stream", "name": o.stream, "text": split_lines(o.text)}
            for o in cell.outputs
        ],
        "source": split_lines(cell.source),
    }


def _load_cell(
    index: int, raw: object, default: CellType | None, language: str, notes: _Notes
) -> CellDraft:
    where = f"cell {index}"
    if not isinstance(raw, dict):
        raise ImportFormatError(f"{where} is not an object")
    kind = raw.get("cell_type")
    source = join_lines(raw.get("source", ""))
    metadata = raw.get("metadata")
    metadata = dict(metadata) if isinstance(metadata, dict) else {}
    own = metadata.pop("nixstudio", None)
    own = own if isinstance(own, dict) else {}
    cell_id = raw.get("id") if isinstance(raw.get("id"), str) else None

    if kind == "markdown":
        return CellDraft(CellType.MARKDOWN, source, metadata=metadata, id=cell_id)
    if kind == "raw":
        notes.raw += 1
        return CellDraft(CellType.MARKDOWN, source, metadata=metadata, id=cell_id)
    if kind != "code":
        raise ImportFormatError(f"{where} has an unknown cell_type {kind!r}")

    chosen = _kind_of(own.get("kind"))
    magic = _MAGIC.match(source)
    if chosen is None and magic:
        chosen = _LANGUAGES[magic.group(1)]
    if magic:
        source = source[magic.end() :]
    chosen = chosen or default
    if chosen is None:  # code in a language we do not run: keep it, do not mislabel it
        notes.foreign[language] = notes.foreign.get(language, 0) + 1
        fence = f"```{language}\n{source.rstrip(chr(10))}\n```"
        return CellDraft(CellType.MARKDOWN, fence, metadata=metadata, id=cell_id)

    mode = own.get("mode")
    count = raw.get("execution_count")
    return CellDraft(
        kind=chosen,
        source=source,
        mode=EvalMode.INSTANTIATE if mode == "instantiate" else EvalMode.EVAL,
        json_output=own.get("json_output") is True,
        metadata=metadata,
        id=cell_id,
        execution_count=count if isinstance(count, int) and not isinstance(count, bool) else None,
        outputs=_load_outputs(raw.get("outputs"), notes),
        last_run=last_run_from(own.get("last_run")),
    )


def _kind_of(value: object) -> CellType | None:
    for kind in (CellType.NIX, CellType.BASH):
        if value == kind:
            return kind
    return None


def _load_outputs(value: object, notes: _Notes) -> tuple[Output, ...]:
    if not isinstance(value, list):
        return ()
    found: list[Output] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        kind = item.get("output_type")
        if kind == "stream":
            name = "stderr" if item.get("name") == "stderr" else "stdout"
            found.append(Output(name, join_lines(item.get("text", ""))))
        elif kind in ("execute_result", "display_data"):
            text = plain(item.get("data"))
            if text:
                found.append(Output("stdout", text))
            else:
                notes.dropped_outputs += 1
        elif kind == "error":
            trace = "\n".join(str(line) for line in item.get("traceback", []) or [])
            text = _ANSI.sub("", trace) or f"{item.get('ename', 'error')}: {item.get('evalue', '')}"
            found.append(Output("stderr", text + "\n"))
    return tuple(found)
