"""Exceptions of the runner. The API layer maps each one to an HTTP status."""

from __future__ import annotations


class RunnerError(Exception):
    """Base class of every error raised by ``nixstudio.runner`` itself (not by user code)."""


class RunRejectedError(RunnerError):
    """The request itself is unacceptable (empty or oversized code)."""


class RunnerDisabledError(RunnerError):
    """The requested kind of cell is switched off by configuration."""


class RunnerBusyError(RunnerError):
    """Too many cells are running or waiting; try again shortly."""


class RunnerUnavailableError(RunnerError):
    """The chosen way of running cells cannot work here (a binary is missing, or we are
    shutting down)."""
