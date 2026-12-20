"""A notebook as one text file, for people who want plain ``.nix`` in an editor and in git.

The layout is the "percent" style other notebook-as-text tools use. Nothing but a comment
marker separates cells, so the file is mostly ordinary Nix::

    # title: Learning let-in
    # tags: nix, basics

    # %% [markdown]
    # Markdown lines are comments.

    # %% nix
    let x = 2; in x * 21

    # %% nix mode=instantiate json
    derivation { ... }

    # %% bash
    # echo bash cells are comments too

A file with no markers at all is simply one Nix cell, so any existing ``.nix`` file imports.
Outputs are not exported. One edge: a Nix line that starts with ``# %%`` would read as a
marker, so on export it gets an extra space (``#  %%``); it is a comment either way.
"""

from __future__ import annotations

import re

from nixstudio.notebooks.errors import ImportFormatError
from nixstudio.notebooks.models import CellDraft, CellType, Notebook, NotebookDraft
from nixstudio.notebooks.validation import newlines
from nixstudio.runner import EvalMode

_MARKER = re.compile(r"# %%(?:[ \t]+(.*))?")
_HEADER = re.compile(r"#[ \t]*(title|tags):[ \t]*(.*)")
_KINDS = {
    "markdown": CellType.MARKDOWN,
    "md": CellType.MARKDOWN,
    "nix": CellType.NIX,
    "bash": CellType.BASH,
    "sh": CellType.BASH,
}


class NixFileFormat:
    name = "nix"
    extension = ".nix"
    media_type = "text/x-nix"
    description = "Plain text with # %% markers: readable in any editor, friendly to git."

    def dumps(self, notebook: Notebook) -> str:
        lines = [f"# title: {notebook.title}"]
        if notebook.tags:
            lines.append(f"# tags: {', '.join(notebook.tags)}")
        for cell in notebook.cells:
            lines += ["", _marker(cell.kind, cell.mode, cell.json_output)]
            if cell.kind is CellType.NIX:
                lines += [_escape(line) for line in cell.source.split("\n")]
            else:
                lines += [f"# {line}" if line else "#" for line in cell.source.split("\n")]
        return "\n".join(lines) + "\n"

    def sniff(self, text: str) -> bool:
        return True  # the fallback: any text is at least one Nix cell

    def loads(self, text: str) -> NotebookDraft:
        lines = newlines(text).split("\n")
        title, tags, start = _header(lines)
        cells: list[CellDraft] = []
        current: tuple[CellType, EvalMode, bool] | None = None
        body: list[str] = []

        def close() -> None:
            nonlocal body
            source = _source(current[0], body) if current else "\n".join(body).strip("\n")
            if current is not None or source:
                kind, mode, as_json = current or (CellType.NIX, EvalMode.EVAL, False)
                cells.append(CellDraft(kind, source, mode, as_json))
            body = []

        for number, line in enumerate(lines[start:], start=start + 1):
            marker = _MARKER.fullmatch(line.rstrip())
            if marker is None:
                body.append(line)
                continue
            close()
            current = _parse_marker(marker.group(1) or "", number)
        close()
        return NotebookDraft(title=title, cells=tuple(cells), tags=tags)


def _marker(kind: CellType, mode: EvalMode, as_json: bool) -> str:
    if kind is CellType.MARKDOWN:
        return "# %% [markdown]"
    parts = ["# %%", str(kind)]
    if kind is CellType.NIX and mode is EvalMode.INSTANTIATE:
        parts.append("mode=instantiate")
    if kind is CellType.NIX and as_json:
        parts.append("json")
    return " ".join(parts)


def _escape(line: str) -> str:
    return "#  %%" + line[4:] if _MARKER.fullmatch(line.rstrip()) else line


def _header(lines: list[str]) -> tuple[str | None, tuple[str, ...], int]:
    """The ``# title:`` / ``# tags:`` lines at the very top, and where the body starts."""
    title: str | None = None
    tags: tuple[str, ...] = ()
    index = 0
    while index < len(lines):
        match = _HEADER.fullmatch(lines[index].rstrip())
        if match is None:
            break
        if match.group(1) == "title":
            title = match.group(2).strip() or None
        else:
            tags = tuple(part.strip() for part in match.group(2).split(",") if part.strip())
        index += 1
    return title, tags, index


def _parse_marker(spec: str, number: int) -> tuple[CellType, EvalMode, bool]:
    tokens = spec.replace("[", " ").replace("]", " ").split()
    kind = CellType.NIX
    if tokens:
        found = _KINDS.get(tokens[0].lower())
        if found is None:
            raise ImportFormatError(
                f"line {number}: unknown cell kind {tokens[0]!r} (use markdown, nix or bash)"
            )
        kind, tokens = found, tokens[1:]
    mode, as_json = EvalMode.EVAL, False
    for token in tokens:
        option, _, value = token.partition("=")
        if option == "mode" and value == "instantiate":
            mode = EvalMode.INSTANTIATE
        elif option == "json" and value.lower() not in {"false", "0", "no"}:
            as_json = True
    return kind, mode, as_json


def _source(kind: CellType, body: list[str]) -> str:
    if kind is CellType.NIX:
        return "\n".join(body).strip("\n")
    lines = [_uncomment(line) for line in body]
    return "\n".join(lines).strip("\n")


def _uncomment(line: str) -> str:
    if line.startswith("# "):
        return line[2:]
    return "" if line.rstrip() == "#" else line
