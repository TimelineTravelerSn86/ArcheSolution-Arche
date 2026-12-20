"""The commands of the simulated terminal. ``builtin_registry()`` assembles them."""

from nixstudio.terminal.commands import (
    coreutils,
    filters,
    nixcli,
    nixenv,
    nixeval,
    nixos,
    nixshell,
    nixstore,
)
from nixstudio.terminal.commands.registry import (
    CommandContext,
    CommandRegistry,
    CommandSpec,
    Handler,
    Services,
    UsageError,
)


def builtin_registry() -> CommandRegistry:
    """Every command that ships with the terminal."""
    registry = CommandRegistry()
    for module in (coreutils, filters, nixenv, nixshell, nixstore, nixeval, nixcli, nixos):
        for spec in module.commands():
            registry.add(spec)
    return registry


__all__ = [
    "CommandContext",
    "CommandRegistry",
    "CommandSpec",
    "Handler",
    "Services",
    "UsageError",
    "builtin_registry",
]
