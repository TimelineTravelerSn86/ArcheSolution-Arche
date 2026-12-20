"""The diff module's reserved settings (``DiffConfig(None)`` gives the defaults).

All are read live: a change applies to the next request.
"""

from __future__ import annotations

from arche.core import SettingRef, SettingsView
from arche.core.casts import positive_int, to_bool

DEFAULT_FLAG_KEYS = (
    "CFLAGS,CXXFLAGS,CPPFLAGS,LDFLAGS,NIX_CFLAGS_COMPILE,NIX_LDFLAGS,RUSTFLAGS,GOFLAGS,"
    "configureFlags,cmakeFlags,mesonFlags,makeFlags,buildFlags,installFlags,checkFlags"
)


class DiffConfig(SettingsView):
    max_input_bytes = SettingRef(
        "diff_max_input_bytes",
        33_554_432,
        positive_int,
        "Largest pasted `nix derivation show` text accepted (UTF-8 bytes).",
    )
    max_derivations = SettingRef(
        "diff_max_derivations", 10_000, positive_int, "Most derivations one document may hold."
    )
    max_depth = SettingRef(
        "diff_max_depth",
        6,
        positive_int,
        "How many levels of rebuilt inputs a recursive diff follows.",
    )
    max_nodes = SettingRef(
        "diff_max_nodes",
        300,
        positive_int,
        "Most derivation pairs one diff compares before it stops following inputs.",
    )
    context_lines = SettingRef(
        "diff_context_lines", 3, positive_int, "Unchanged lines shown around a changed line."
    )
    max_value_chars = SettingRef(
        "diff_max_value_chars",
        20_000,
        positive_int,
        "Longest environment value compared (longer ones are cut, and say so).",
    )
    flag_keys = SettingRef(
        "diff_flag_keys",
        DEFAULT_FLAG_KEYS,
        str,
        "Comma-separated environment variables treated as build flags: a change to one is "
        "reported on its own.",
    )
    samples = SettingRef(
        "diff_samples", True, to_bool, "Allow the built-in `sample:<name>` derivations."
    )
