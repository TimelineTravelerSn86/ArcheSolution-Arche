"""nixstudio.terminal: a simulated NixOS terminal to learn on without risking anything.

A session is a small machine that exists only in memory: a file system, the user's profile
and its generations, a system configuration and its generations, nested ``nix-shell``
environments, and a store of packages. Commands read and change that machine; nothing touches
the real computer. Only ``nix eval``, ``nix-instantiate`` and ``nix repl`` reach the runner,
which has its own limits.
"""

from nixstudio.terminal._meta import NAME, VERSION
from nixstudio.terminal.api import TerminalApi
from nixstudio.terminal.commands import (
    CommandContext,
    CommandRegistry,
    CommandSpec,
    Handler,
    Services,
    UsageError,
    builtin_registry,
)
from nixstudio.terminal.errors import (
    InvalidCommandLineError,
    InvalidSessionRequestError,
    SessionBusyError,
    SessionLimitError,
    SessionNotFoundError,
    TerminalError,
)
from nixstudio.terminal.interpreter import Interpreter
from nixstudio.terminal.machine import Machine
from nixstudio.terminal.models import (
    CommandInfo,
    HistoryEntry,
    Outcome,
    SessionInfo,
    TerminalStatus,
    Turn,
)
from nixstudio.terminal.properties import TerminalConfig, valid_name
from nixstudio.terminal.protocols import TerminalProtocol, TerminalSettings
from nixstudio.terminal.service import TerminalService, clip
from nixstudio.terminal.universe import Package, Universe
from nixstudio.terminal.vfs import FsError, VirtualFS

__version__ = VERSION

__all__ = [
    "NAME",
    "CommandContext",
    "CommandInfo",
    "CommandRegistry",
    "CommandSpec",
    "FsError",
    "Handler",
    "HistoryEntry",
    "Interpreter",
    "InvalidCommandLineError",
    "InvalidSessionRequestError",
    "Machine",
    "Outcome",
    "Package",
    "Services",
    "SessionBusyError",
    "SessionInfo",
    "SessionLimitError",
    "SessionNotFoundError",
    "TerminalApi",
    "TerminalConfig",
    "TerminalError",
    "TerminalProtocol",
    "TerminalService",
    "TerminalSettings",
    "TerminalStatus",
    "Turn",
    "Universe",
    "UsageError",
    "VirtualFS",
    "builtin_registry",
    "clip",
    "valid_name",
]
