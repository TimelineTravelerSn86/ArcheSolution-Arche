"""Small conversions the formats share."""

from __future__ import annotations

import json
from typing import Any

from nixstudio.notebooks.errors import ImportFormatError
from nixstudio.notebooks.models import CellType, LastRun, Output
from nixstudio.runner import EvalMode


def cell_type_of(value: object, *, where: str) -> CellType:
    try:
        return CellType(str(value))
    except ValueError:
        raise ImportFormatError(
            f"{where}: unknown cell kind {value!r} (use markdown, nix or bash)"
        ) from None


def eval_mode_of(value: object) -> EvalMode:
    try:
        return EvalMode(str(value))
    except ValueError:
        return EvalMode.EVAL


def outputs_from(value: object) -> tuple[Output, ...]:
    """Our own ``{"stream", "text"}`` outputs; anything malformed is skipped."""
    if not isinstance(value, list):
        return ()
    found = []
    for item in value:
        if (
            isinstance(item, dict)
            and item.get("stream") in {"stdout", "stderr"}
            and isinstance(item.get("text"), str)
        ):
            found.append(Output(item["stream"], item["text"]))
    return tuple(found)


def last_run_from(value: object) -> LastRun | None:
    if not isinstance(value, dict):
        return None
    try:
        exit_code = value.get("exit_code")
        return LastRun(
            runner=str(value["runner"]),
            command=str(value.get("command", "")),
            exit_code=exit_code if isinstance(exit_code, int) else None,
            duration_ms=float(value.get("duration_ms", 0.0)),
            timed_out=bool(value.get("timed_out", False)),
            truncated=bool(value.get("truncated", False)),
            ran_at=float(value.get("ran_at", 0.0)),
        )
    except KeyError, TypeError, ValueError:
        return None


def json_object(text: str) -> dict[str, Any] | None:
    """``text`` as a JSON object, or None. Never raises: this is for guessing a format."""
    if not text.lstrip().startswith("{"):
        return None  # cheap exit for plain text, the common case for ``.nix`` files
    try:
        document = json.loads(text)
    except ValueError:
        return None
    return document if isinstance(document, dict) else None


def join_lines(value: object) -> str:
    """nbformat stores text as a string or a list of strings; both mean the same."""
    if isinstance(value, str):
        return value
    if isinstance(value, list) and all(isinstance(part, str) for part in value):
        return "".join(value)
    raise ImportFormatError("expected text or a list of text lines")


def split_lines(text: str) -> list[str]:
    """The inverse of ``join_lines``, the way Jupyter writes it (newlines kept)."""
    return text.splitlines(keepends=True)


def plain(data: Any) -> str:
    """The text/plain part of an nbformat output ``data`` bundle."""
    if isinstance(data, dict):
        return join_lines(data.get("text/plain", ""))
    return ""
