"""The rules every notebook, cell, title and tag must satisfy. Limits are read live."""

from __future__ import annotations

import json
import re
import secrets
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from nixstudio.notebooks.errors import InvalidNotebookError, LimitExceededError
from nixstudio.notebooks.properties import NotebooksConfig

_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")  # also what nbformat 4.5 allows for a cell id


def new_id() -> str:
    return secrets.token_hex(6)


def valid_id(value: object) -> bool:
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def newlines(text: str) -> str:
    """One kind of line ending everywhere: search, diffs and exports stay predictable."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _has_control(text: str) -> bool:
    return any(unicodedata.category(ch) == "Cc" for ch in text)


class Rules:
    """Validation against the current settings. Raises ``InvalidNotebookError`` for bad input
    and ``LimitExceededError`` for input that is fine but too big."""

    def __init__(self, config: NotebooksConfig, new_cell_id: Callable[[], str] = new_id) -> None:
        self._config = config
        self.new_cell_id = new_cell_id

    def title(self, value: object) -> str:
        if not isinstance(value, str):
            raise InvalidNotebookError("the title must be text")
        text = " ".join(value.split())
        if not text:
            raise InvalidNotebookError("the title is empty")
        if _has_control(text):
            raise InvalidNotebookError("the title contains control characters")
        limit = self._config.max_title_length
        if len(text) > limit:
            raise LimitExceededError(f"the title is {len(text)} characters; the limit is {limit}")
        return text

    def tag(self, value: object) -> str:
        if not isinstance(value, str):
            raise InvalidNotebookError("a tag must be text")
        text = "-".join(value.split()).lower()
        if not text:
            raise InvalidNotebookError("a tag is empty")
        if _has_control(text):
            raise InvalidNotebookError("a tag contains control characters")
        limit = self._config.max_tag_length
        if len(text) > limit:
            raise LimitExceededError(f"the tag {text[:20]!r}... is longer than {limit} characters")
        return text

    def tags(self, values: Iterable[object]) -> tuple[str, ...]:
        """Normalised, without duplicates, sorted (the store keeps no order of its own)."""
        found = {self.tag(value) for value in values}
        limit = self._config.max_tags
        if len(found) > limit:
            raise LimitExceededError(f"{len(found)} tags; the limit is {limit}")
        return tuple(sorted(found))

    def source(self, value: object) -> str:
        if not isinstance(value, str):
            raise InvalidNotebookError("a cell's source must be text")
        if "\x00" in value:
            raise InvalidNotebookError("a cell's source contains a NUL character")
        text = newlines(value)
        size, limit = len(text.encode("utf-8")), self._config.max_cell_bytes
        if size > limit:
            raise LimitExceededError(f"the cell is {size} bytes; the limit is {limit}")
        return text

    def metadata(self, value: object) -> dict[str, Any]:
        if value is None:
            return {}
        if not isinstance(value, Mapping):
            raise InvalidNotebookError("metadata must be an object")
        try:
            encoded = json.dumps(dict(value), allow_nan=False, ensure_ascii=False)
        except (TypeError, ValueError) as exc:
            raise InvalidNotebookError(f"metadata must be plain JSON: {exc}") from exc
        limit = self._config.max_metadata_bytes
        if len(encoded.encode("utf-8")) > limit:
            raise LimitExceededError(f"metadata is larger than {limit} bytes")
        decoded: dict[str, Any] = json.loads(encoded)
        return decoded

    def cell_id(self, value: object | None, taken: set[str]) -> str:
        """``value`` if it is a usable, unused id, otherwise a fresh one."""
        if isinstance(value, str) and valid_id(value) and value not in taken:
            return value
        while True:
            candidate = self.new_cell_id()
            if candidate not in taken:
                return candidate

    def cell_count(self, count: int) -> None:
        limit = self._config.max_cells
        if count > limit:
            raise LimitExceededError(f"{count} cells; the limit is {limit}")

    def notebook_bytes(self, size: int) -> None:
        limit = self._config.max_notebook_bytes
        if size > limit:
            raise LimitExceededError(f"the notebook would be {size} bytes; the limit is {limit}")

    def limit(self, value: int | None) -> int:
        """A page size within bounds; ``None`` means the default."""
        config = self._config
        if value is None:
            return min(config.default_page_size, config.max_page_size)
        if value < 1:
            raise InvalidNotebookError("limit must be at least 1")
        return min(value, config.max_page_size)

    def offset(self, value: int) -> int:
        if value < 0:
            raise InvalidNotebookError("offset must not be negative")
        return value
