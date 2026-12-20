"""The terminal module's reserved settings (``TerminalConfig(None)`` gives the defaults).

All are read live: a change applies to the next command or session.
"""

from __future__ import annotations

import re

from arche.core import SettingRef, SettingsView
from arche.core.casts import positive_float, positive_int, to_bool

_NAME = re.compile(r"[A-Za-z0-9_-]{1,32}")


def valid_name(value: object) -> str:
    """A host or user name: 1 to 32 letters, digits, dashes or underscores."""
    text = str(value).strip()
    if _NAME.fullmatch(text) is None:
        raise ValueError("must be 1 to 32 letters, digits, dashes or underscores")
    return text


class TerminalConfig(SettingsView):
    max_sessions = SettingRef(
        "terminal_max_sessions", 8, positive_int, "Terminal sessions one owner may have open."
    )
    session_ttl = SettingRef(
        "terminal_session_ttl",
        1800.0,
        positive_float,
        "Seconds a session may sit idle before it is forgotten.",
    )
    max_line_bytes = SettingRef(
        "terminal_max_line_bytes", 4096, positive_int, "Longest command line (UTF-8 bytes)."
    )
    max_output_bytes = SettingRef(
        "terminal_max_output_bytes",
        65_536,
        positive_int,
        "Output kept per stream for one command line; the rest is cut and the turn marked.",
    )
    history_size = SettingRef(
        "terminal_history_size", 200, positive_int, "Command lines a session remembers."
    )
    hostname = SettingRef(
        "terminal_hostname", "nixos", valid_name, "Host name of a new simulated machine."
    )
    user = SettingRef("terminal_user", "demo", valid_name, "User name on the simulated machine.")
    max_files = SettingRef(
        "terminal_max_files",
        200,
        positive_int,
        "Files and directories a session may create in its simulated file system.",
    )
    max_file_bytes = SettingRef(
        "terminal_max_file_bytes", 16_384, positive_int, "Largest simulated file (UTF-8 bytes)."
    )
    eval_enabled = SettingRef(
        "terminal_eval_enabled",
        True,
        to_bool,
        "Let `nix eval`, `nix-instantiate` and `nix repl` evaluate expressions through the "
        "runner (everything else in the terminal is simulated and runs nothing).",
    )
