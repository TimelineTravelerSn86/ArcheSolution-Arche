"""nixstudio.scope: what a Nix cell can see when it is evaluated.

A cell is evaluated with the definitions of the cells above it, and with the nixpkgs its
notebook locks. Both come from the notebook's source alone, never from what happened to run
before, so the same notebook gives the same program every time.

This file is only the module's public surface; everything is implemented elsewhere.
"""

from nixstudio.scope._meta import NAME, VERSION
from nixstudio.scope.api import ScopeApi
from nixstudio.scope.errors import LockError, ScopeError
from nixstudio.scope.models import Program, Segment, Source
from nixstudio.scope.properties import ScopeConfig
from nixstudio.scope.protocols import ScopeProtocol, ScopeSettings
from nixstudio.scope.service import ScopeService

__version__ = VERSION

__all__ = [
    "NAME",
    "LockError",
    "Program",
    "ScopeApi",
    "ScopeConfig",
    "ScopeError",
    "ScopeProtocol",
    "ScopeService",
    "ScopeSettings",
    "Segment",
    "Source",
]
