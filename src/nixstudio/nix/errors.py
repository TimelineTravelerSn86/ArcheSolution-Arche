"""Exceptions of the Nix command-line extension."""

from __future__ import annotations


class NixError(Exception):
    """Base class of every error raised by ``nixstudio.nix`` itself."""


class NixUnavailableError(NixError):
    """Nix is not installed (or not on PATH), or its settings cannot be used."""


class NixTargetNotAllowedError(NixError):
    """What was asked about may not be handed to nix: not a store path, a symlink out of the
    store, or an installable while those are switched off."""


class NixCommandError(NixError):
    """Nix ran and failed. ``stderr`` is what it said (cut to a reasonable length)."""

    def __init__(self, message: str, *, code: int | None = None, stderr: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.stderr = stderr


class NixTimeoutError(NixError):
    """Nix did not finish within the time allowed; it was killed."""


class NixOutputTooLargeError(NixError):
    """Nix printed more than ``nix_max_output_bytes``; it was killed."""
