"""Looking at and making store paths: ``nix path-info``, ``nix why-depends``, ``nix-build``
and ``nix build``. Paths and sizes come from the same samples as the closure view."""

from __future__ import annotations

from collections.abc import Sequence
from itertools import pairwise

from nixstudio.nix import human_size
from nixstudio.terminal.commands.registry import CommandContext, CommandSpec, UsageError
from nixstudio.terminal.commands.support import installable, parse_short
from nixstudio.terminal.models import Outcome
from nixstudio.terminal.vfs import FsError, join

GROUP = "nix"


def _error(text: str) -> Outcome:
    return Outcome.fail(f"error: {text}")


def _text(lines: Sequence[str]) -> str:
    return "".join(line + "\n" for line in lines)


async def sub_path_info(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    flags: set[str] = set()
    names: list[str] = []
    long = {"--recursive": "r", "--size": "s", "--closure-size": "S", "--human-readable": "h"}
    for arg in args:
        if arg in long:
            flags.add(long[arg])
        elif arg.startswith("-") and not arg.startswith("--") and len(arg) > 1:
            more, _ = parse_short([arg], "rsSh")
            flags |= more
        elif arg.startswith("-"):
            raise UsageError(f"unsupported option '{arg}'")
        else:
            names.append(arg)
    if not names:
        raise UsageError("expected an installable, such as nixpkgs#hello")
    universe, machine = ctx.services.universe, ctx.machine
    out: list[str] = []
    fetched = ""
    for name in names:
        package, problem = installable(ctx, name)
        if package is None:
            return Outcome(_text(out), fetched + f"error: {problem}\n", 1)
        fetched += machine.fetch([package])
        analysis = universe.closure(package)
        rows = universe.closure_paths(package)
        if "r" not in flags:
            rows = rows[:1]
        for pid, path, size in rows:
            line = path
            for key, value in (("s", size), ("S", analysis.node(pid).closure_size)):
                if key in flags:
                    line += "\t" + (human_size(value).rjust(9) if "h" in flags else f"{value:>11}")
            out.append(line)
    return Outcome(_text(out), fetched)


async def sub_why_depends(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    names = [arg for arg in args if not arg.startswith("-")]
    if len(names) != 2:
        raise UsageError("expected two installables: the package and what it should depend on")
    universe = ctx.services.universe
    packages = []
    for name in names:
        package, problem = installable(ctx, name)
        if package is None:
            return _error(problem)
        packages.append(package)
    top, wanted = packages
    top_path, wanted_path = universe.path(top), universe.path(wanted)
    analysis = universe.closure(top)
    pid = wanted_path.rsplit("/", 1)[-1]
    chain = analysis.why(pid) if pid in analysis.index else None
    if chain is None:
        return _error(f"'{top_path}' does not depend on '{wanted_path}'")
    lines = [top_path]
    members = analysis.closure.packages
    for depth, (_, target) in enumerate(pairwise(chain)):
        indent = "    " * depth
        pname = members[target].pname
        library = pname if pname.startswith("lib") else f"lib{pname}"
        hint = f"bin/{top.main or top.attr}" if depth == 0 else f"lib/{library}.so"
        lines.append(f"{indent}└───{hint}: …{members[target].path}/lib/…")
        lines.append(f"{indent}    → {members[target].path}")
    return Outcome.out(_text(lines))


def _link(ctx: CommandContext, name: str, target: str) -> str:
    """Make the ``result`` link; the error text if it cannot be made."""
    try:
        ctx.machine.fs.symlink(target, join(ctx.machine.cwd, name))
    except FsError as error:
        return f"error: cannot create symlink '{name}': {error}\n"
    return ""


async def nix_build(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    attr: str | None = None
    link: str | None = "result"
    positional: list[str] = []
    items = list(args)
    while items:
        arg = items.pop(0)
        if arg in ("-A", "--attr") and items:
            attr = items.pop(0)
        elif arg in ("-o", "--out-link") and items:
            link = items.pop(0)
        elif arg == "--no-out-link":
            link = None
        elif arg.startswith("-"):
            raise UsageError(f"unsupported option '{arg}'")
        else:
            positional.append(arg)
    if attr is None:
        return _error(
            "no argument specified and no 'default.nix' file found: "
            "use nix-build '<nixpkgs>' -A name"
        )
    if positional not in ([], ["<nixpkgs>"]):
        return _error(
            "this simulation builds only attributes of <nixpkgs>: nix-build '<nixpkgs>' -A name"
        )
    package = ctx.services.universe.get(attr)
    if package is None:
        return _error(f"attribute '{attr}' in selection path '{attr}' not found")
    path = ctx.services.universe.path(package)
    fetched = ctx.machine.fetch([package])
    problem = _link(ctx, link, path) if link else ""
    return Outcome(f"{path}\n", fetched + problem, 1 if problem else 0)


async def sub_build(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    link: str | None = "result"
    print_paths = False
    names: list[str] = []
    items = list(args)
    while items:
        arg = items.pop(0)
        if arg in ("-o", "--out-link") and items:
            link = items.pop(0)
        elif arg == "--no-link":
            link = None
        elif arg == "--print-out-paths":
            print_paths = True
        elif arg in ("-L", "--print-build-logs", "--impure"):
            continue
        elif arg.startswith("-"):
            raise UsageError(f"unsupported option '{arg}'")
        else:
            names.append(arg)
    if not names:
        raise UsageError("expected an installable, such as nixpkgs#hello")
    out: list[str] = []
    fetched = ""
    for index, name in enumerate(names):
        package, problem = installable(ctx, name)
        if package is None:
            return Outcome(_text(out), fetched + f"error: {problem}\n", 1)
        path = ctx.services.universe.path(package)
        fetched += ctx.machine.fetch([package])
        out.append(path)
        if link:
            problem_text = _link(ctx, link if index == 0 else f"{link}-{index}", path)
            if problem_text:
                return Outcome(_text(out) if print_paths else "", fetched + problem_text, 1)
    return Outcome(_text(out) if print_paths else "", fetched)


def commands() -> tuple[CommandSpec, ...]:
    return (
        CommandSpec(
            "nix-build",
            GROUP,
            "build a package and link the result here",
            "nix-build '<nixpkgs>' -A name [-o link] [--no-out-link]",
            nix_build,
        ),
    )
