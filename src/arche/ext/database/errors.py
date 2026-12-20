"""Exceptions of the database extension."""

from __future__ import annotations


class DatabaseError(Exception):
    """Base class of every error raised by ``arche.ext.database`` itself."""


class DatabaseNotStartedError(DatabaseError):
    """The database is used before the extension started (or after it stopped)."""


class DatabaseBusyError(DatabaseError):
    """The task pool had no room for the call; try again shortly."""


class MigrationError(DatabaseError):
    """A migration is malformed, was edited after it ran, is out of order, or failed."""
