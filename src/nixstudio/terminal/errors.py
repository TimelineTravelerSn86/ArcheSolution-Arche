"""Exceptions of the terminal module. The API layer maps each one to an HTTP status.

Mistakes *inside* the simulated shell (a command that does not exist, a syntax error, a failing
``nix-env``) are not errors here: they are output with an exit code, like in a real terminal.
These are for the session itself.
"""

from __future__ import annotations


class TerminalError(Exception):
    """Base class of every error raised by ``nixstudio.terminal`` itself."""


class SessionNotFoundError(TerminalError):
    """No such session (it may have expired, or belong to someone else)."""


class SessionLimitError(TerminalError):
    """The owner already has as many sessions as are allowed."""


class SessionBusyError(TerminalError):
    """A command is still running in this session: wait for it before sending the next."""


class InvalidCommandLineError(TerminalError):
    """The line cannot be accepted at all: not text, contains a NUL, or too long."""


class InvalidSessionRequestError(TerminalError):
    """The request to open a session is unacceptable (a host name that is not a plain name)."""
