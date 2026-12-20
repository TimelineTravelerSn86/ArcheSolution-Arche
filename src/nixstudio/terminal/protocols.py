"""Every contract of the terminal module."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from nixstudio.terminal.models import (
    CommandInfo,
    HistoryEntry,
    SessionInfo,
    TerminalStatus,
    Turn,
)


@runtime_checkable
class TerminalSettings(Protocol):
    """The settings this module reserves (missing keys fall back to ``TerminalConfig``)."""

    @property
    def terminal_max_sessions(self) -> int: ...

    @property
    def terminal_session_ttl(self) -> float: ...

    @property
    def terminal_max_line_bytes(self) -> int: ...

    @property
    def terminal_max_output_bytes(self) -> int: ...

    @property
    def terminal_history_size(self) -> int: ...

    @property
    def terminal_hostname(self) -> str: ...

    @property
    def terminal_user(self) -> str: ...

    @property
    def terminal_max_files(self) -> int: ...

    @property
    def terminal_max_file_bytes(self) -> int: ...

    @property
    def terminal_eval_enabled(self) -> bool: ...


@runtime_checkable
class TerminalProtocol(Protocol):
    """A simulated NixOS terminal. Nothing a session does touches the real machine: the file
    system, packages, generations and services are all in memory. (Only ``nix eval``,
    ``nix-instantiate`` and ``nix repl`` reach the runner, which has its own limits.)

    Every method takes the ``owner`` the work is done for; another owner's session does not
    exist as far as the caller can tell."""

    def open(self, owner: str, *, hostname: str | None = None) -> SessionInfo:
        """Start a session. Raises ``SessionLimitError`` when the owner has too many."""
        ...

    def get(self, owner: str, session_id: str) -> SessionInfo: ...

    def sessions(self, owner: str) -> tuple[SessionInfo, ...]: ...

    async def execute(self, owner: str, session_id: str, line: str) -> Turn:
        """Run one command line. Mistakes in the line (an unknown command, a syntax error) are
        not exceptions: they are the turn's output and exit code, as in a real shell."""
        ...

    def history(
        self, owner: str, session_id: str, limit: int | None = None
    ) -> tuple[HistoryEntry, ...]:
        """The most recent command lines, oldest first."""
        ...

    def close(self, owner: str, session_id: str) -> None: ...

    def commands(self) -> tuple[CommandInfo, ...]: ...

    def status(self) -> TerminalStatus: ...
