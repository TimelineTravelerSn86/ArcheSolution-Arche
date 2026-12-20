"""Ambient context: fields attached to every record emitted inside a ``with`` block."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from types import MappingProxyType

_EMPTY: Mapping[str, object] = MappingProxyType({})
_context: ContextVar[Mapping[str, object]] = ContextVar("arche_log_context", default=_EMPTY)


def current_context() -> Mapping[str, object]:
    return _context.get()


@contextmanager
def log_context(**fields: object) -> Iterator[None]:
    """Works across threads and asyncio tasks (each gets its own view)."""
    token = _context.set({**_context.get(), **fields})
    try:
        yield
    finally:
        _context.reset(token)
