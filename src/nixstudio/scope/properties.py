"""Settings reserved by nixstudio.scope; defaults live beside the code."""

from __future__ import annotations

from arche.core import SettingRef, SettingsView
from arche.core.casts import to_bool


class ScopeConfig(SettingsView):
    enabled = SettingRef(
        "scope_enabled",
        True,
        to_bool,
        "Let a Nix cell use the definitions of the cells above it, and honour nixpkgs lock lines.",
    )
    nixpkgs_url = SettingRef(
        "scope_nixpkgs_url",
        "https://github.com/NixOS/nixpkgs/archive/{rev}.tar.gz",
        str,
        "Where a locked nixpkgs is fetched from; {rev} is the commit. Point it at a mirror "
        "for a server that may not reach GitHub.",
    )
