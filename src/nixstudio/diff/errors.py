"""Exceptions of the diff module. The API layer maps each one to an HTTP status."""

from __future__ import annotations


class DiffError(Exception):
    """Base class of every error raised by ``nixstudio.diff`` itself."""


class InvalidDerivationDataError(DiffError):
    """The text is not ``nix derivation show`` output (or is damaged)."""


class DiffTooLargeError(DiffError):
    """More derivations or bytes than the configured limits allow."""


class DerivationNotFoundError(DiffError):
    """The data has no such derivation, or several and none was chosen."""


class DiffSourceNotAllowedError(DiffError):
    """A built-in sample was asked for while samples are switched off."""


class DiffUnavailableError(DiffError):
    """The work cannot be done now: no nix to ask, or the task pool is full."""
