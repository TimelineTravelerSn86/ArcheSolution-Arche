"""The Nix extension's reserved settings (``NixConfig(None)`` gives the defaults)."""

from __future__ import annotations

from arche.core import SettingRef, SettingsView
from arche.core.casts import positive_float, positive_int, to_bool


class NixConfig(SettingsView):
    command = SettingRef(
        "nix_command", "nix", str, "The nix executable (a name on PATH or a path)."
    )
    args = SettingRef(
        "nix_args",
        "--extra-experimental-features nix-command",
        str,
        "Arguments put before every nix call (shell-style quoting). The default makes "
        "`nix path-info` and `nix derivation show` work where nix-command is not yet enabled.",
    )
    timeout = SettingRef(
        "nix_timeout", 30.0, positive_float, "Seconds a nix call may take before it is killed."
    )
    max_output_bytes = SettingRef(
        "nix_max_output_bytes",
        33_554_432,
        positive_int,
        "Most a nix call may print (UTF-8 bytes); beyond that it is killed.",
    )
    resolve_symlinks = SettingRef(
        "nix_resolve_symlinks",
        True,
        to_bool,
        "Accept an absolute path such as /run/current-system that points into the store.",
    )
    allow_installables = SettingRef(
        "nix_allow_installables",
        False,
        to_bool,
        "Accept flake references and attribute paths (`nixpkgs#hello`). Off by default: nix "
        "may evaluate code and fetch from the network to answer.",
    )
