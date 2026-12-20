"""Every contract of the Nix command-line extension."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, runtime_checkable


@runtime_checkable
class NixSettings(Protocol):
    """The settings this module reserves (missing keys fall back to ``NixConfig``)."""

    @property
    def nix_command(self) -> str: ...

    @property
    def nix_args(self) -> str: ...

    @property
    def nix_timeout(self) -> float: ...

    @property
    def nix_max_output_bytes(self) -> int: ...

    @property
    def nix_resolve_symlinks(self) -> bool: ...

    @property
    def nix_allow_installables(self) -> bool: ...


@runtime_checkable
class NixProtocol(Protocol):
    """Asking the ``nix`` command-line tool a question and getting its answer as text."""

    @property
    def available(self) -> bool:
        """Whether the nix executable can be found right now."""
        ...

    @property
    def version(self) -> str | None:
        """What ``nix --version`` said at start-up, if anything."""
        ...

    @property
    def allows_installables(self) -> bool:
        """Whether flake references and attribute paths may be passed to nix."""
        ...

    def resolve_target(self, target: str) -> str:
        """What to hand to nix for something a user named: a store path (also when they gave a
        file inside one, or a symlink into the store) or, if allowed, an installable. Raises
        ``NixTargetNotAllowedError`` for anything else, including anything that could be read
        as an option."""
        ...

    async def run(self, argv: Sequence[str], *, timeout: float | None = None) -> str:
        """Run ``nix <nix_args> <argv>`` and return what it printed. Raises ``NixError``s:
        not installed, failed (with its message), too slow, or too much output. Never uses a
        shell; the environment holds no secrets; a cancelled call kills the process group."""
        ...
