"""TOML or JSON settings files."""

from __future__ import annotations

import json
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from arche.settings.errors import SettingsSourceError


def flatten(data: Mapping[str, Any], *, separator: str = "_", _prefix: str = "") -> dict[str, Any]:
    """``{"log": {"level": "debug"}}`` -> ``{"log_level": "debug"}``; flat keys pass through."""
    flat: dict[str, Any] = {}
    for key, value in data.items():
        name = f"{_prefix}{key}".lower()
        if isinstance(value, Mapping):
            flat.update(flatten(value, separator=separator, _prefix=f"{name}{separator}"))
        else:
            flat[name] = value
    return flat


class FileSource:
    """``.toml`` or ``.json``. Tables are flattened with ``_`` so both styles work::

    log_level = "debug"        # flat
    [log]                      # nested: the same key, log_level
    level = "debug"
    """

    def __init__(
        self, path: str | Path, *, required: bool = False, name: str | None = None
    ) -> None:
        self._path = Path(path)
        self._required = required
        self.name = name or f"file:{self._path.name}"

    def load(self) -> Mapping[str, object]:
        suffix = self._path.suffix.lower()
        if suffix not in {".toml", ".json"}:
            raise SettingsSourceError(
                self.name, f"unsupported file type {suffix!r} (use .toml or .json)"
            )
        try:
            text = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            if self._required:
                raise SettingsSourceError(self.name, f"{self._path} does not exist") from None
            return {}
        except OSError as exc:
            raise SettingsSourceError(self.name, f"cannot read {self._path}: {exc}") from exc
        try:
            data = tomllib.loads(text) if suffix == ".toml" else json.loads(text)
        except ValueError as exc:  # TOMLDecodeError and JSONDecodeError are both ValueErrors
            raise SettingsSourceError(self.name, f"{self._path} is not valid: {exc}") from exc
        if not isinstance(data, dict):
            raise SettingsSourceError(self.name, f"{self._path} must contain a table/object")
        return flatten(data)
