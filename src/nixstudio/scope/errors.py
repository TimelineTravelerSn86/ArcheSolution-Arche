"""Failures of nixstudio.scope: catch ScopeError to catch them all."""

from __future__ import annotations


class ScopeError(Exception):
    """Base class of every error raised by nixstudio.scope."""


class LockError(ScopeError):
    """A nixpkgs lock line that does not lock: not a commit, or two different ones."""
