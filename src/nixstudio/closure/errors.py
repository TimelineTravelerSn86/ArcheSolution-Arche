"""Exceptions of the closure module. The API layer maps each one to an HTTP status."""

from __future__ import annotations


class ClosureError(Exception):
    """Base class of every error raised by ``nixstudio.closure`` itself."""


class InvalidClosureDataError(ClosureError):
    """The text is not ``nix path-info --json`` output (or is damaged)."""


class ClosureTooLargeError(ClosureError):
    """More paths or bytes than the configured limits allow."""


class SourceNotAllowedError(ClosureError):
    """A built-in sample was asked for while samples are switched off."""


class ClosureNotFoundError(ClosureError):
    """No analysis with that id: it expired from the cache or never existed."""


class NodeNotFoundError(ClosureError):
    """The closure has no package with that hash, name or path."""


class ClosureUnavailableError(ClosureError):
    """The work cannot be done now: no nix to ask, or the task pool is full."""
