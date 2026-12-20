"""Helpers shared by sources."""

from __future__ import annotations

from collections.abc import Iterable


def strip_prefix(items: Iterable[tuple[str, str]], prefix: str) -> dict[str, str]:
    """``ARCHE_LOG_LEVEL`` -> ``log_level`` for every name carrying ``prefix`` (any case)."""
    if not prefix:
        raise ValueError("a source prefix must not be empty")
    wanted = prefix.upper()
    found: dict[str, str] = {}
    for name, value in items:
        if len(name) > len(wanted) and name.upper().startswith(wanted):
            found[name[len(wanted) :].lower()] = value
    return found
