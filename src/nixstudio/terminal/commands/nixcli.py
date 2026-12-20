"""The ``nix`` command: the umbrella for the new command line."""

from __future__ import annotations

from collections.abc import Sequence

from nixstudio.terminal.commands.nixeval import sub_eval, sub_repl
from nixstudio.terminal.commands.nixshell import sub_run, sub_shell
from nixstudio.terminal.commands.nixstore import sub_build, sub_path_info, sub_why_depends
from nixstudio.terminal.commands.registry import CommandContext, CommandSpec, UsageError
from nixstudio.terminal.machine import NIX_VERSION
from nixstudio.terminal.models import Outcome
from nixstudio.terminal.universe import SYSTEM

GROUP = "nix"


async def sub_search(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    if not args:
        raise UsageError("expected a package set and search terms: nix search nixpkgs hello")
    source, terms = args[0], list(args[1:])
    if any(term.startswith("-") for term in terms):
        raise UsageError(f"unsupported option '{next(t for t in terms if t.startswith('-'))}'")
    if source.split("#")[0] not in ("nixpkgs", "flake:nixpkgs"):
        return Outcome.fail(f"error: '{source}' is not available in this simulation (use nixpkgs)")
    hits = sorted(ctx.services.universe.search(terms), key=lambda p: p.attr)
    if not hits:
        return Outcome.fail("error: no results for the given search term(s)!")
    blocks = [
        f"* legacyPackages.{SYSTEM}.{p.attr} ({p.version})\n  {p.description}\n" for p in hits
    ]
    return Outcome.out("\n".join(blocks))


SUBCOMMANDS = {
    "search": (sub_search, "search the packages"),
    "shell": (sub_shell, "start a shell with packages (nix shell nixpkgs#hello -c hello)"),
    "run": (sub_run, "run a program from a package (nix run nixpkgs#hello)"),
    "path-info": (sub_path_info, "show store paths, sizes and closures"),
    "why-depends": (sub_why_depends, "explain why one package depends on another"),
    "build": (sub_build, "build a package and link the result here"),
    "eval": (sub_eval, "evaluate an expression (nix eval --expr '1 + 1')"),
    "repl": (sub_repl, "an interactive evaluator"),
}
_QUIET_FLAGS = ("-L", "--print-build-logs", "--impure", "--quiet", "--offline")


async def nix(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    items = list(args)
    while items and items[0].startswith("-"):
        flag = items.pop(0)
        if flag == "--version":
            return Outcome.out(f"nix (Nix) {NIX_VERSION}\n")
        if flag == "--extra-experimental-features" and items:
            items.pop(0)
        elif flag not in _QUIET_FLAGS:
            raise UsageError(f"unrecognised flag '{flag}'")
    if not items:
        width = max(len(name) for name in SUBCOMMANDS)
        lines = ["Usage: nix <command> [options]", "", "Commands:"]
        lines += [f"  {name.ljust(width)}  {summary}" for name, (_, summary) in SUBCOMMANDS.items()]
        return Outcome.out("".join(line + "\n" for line in lines))
    name = items.pop(0)
    entry = SUBCOMMANDS.get(name)
    if entry is None:
        return Outcome.fail(f"error: '{name}' is not a recognised command")
    return await entry[0](ctx, items)


def commands() -> tuple[CommandSpec, ...]:
    return (
        CommandSpec(
            "nix",
            GROUP,
            "the Nix command line: search, run, shell, path-info, why-depends, build, eval, repl",
            "nix <command> [options]   (run `nix` alone to list the commands)",
            nix,
        ),
    )
