"""Commands that read text and print a changed version: the usual ends of a pipeline.

``grep`` matches fixed text, not regular expressions: a pattern typed by a user must never be
able to make the simulation hang."""

from __future__ import annotations

from collections.abc import Sequence

from nixstudio.terminal.commands.registry import CommandContext, CommandSpec, UsageError
from nixstudio.terminal.commands.support import parse_short
from nixstudio.terminal.models import Outcome
from nixstudio.terminal.vfs import FsError, join

GROUP = "text"


def _sources(ctx: CommandContext, files: Sequence[str]) -> tuple[list[tuple[str, str]], list[str]]:
    """``[(name, text)]`` for the files (or standard input), and the errors for unreadable ones."""
    if not files:
        return [("(standard input)", ctx.stdin)], []
    found: list[tuple[str, str]] = []
    errors: list[str] = []
    for name in files:
        try:
            found.append((name, ctx.machine.fs.read(join(ctx.machine.cwd, name))))
        except FsError as error:
            errors.append(f"{name}: {error}")
    return found, errors


def _join(lines: Sequence[str]) -> str:
    return "".join(line + "\n" for line in lines)


async def _grep(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    flags, operands = parse_short(args, "ivcn")
    if not operands:
        raise UsageError("a pattern is required")
    pattern, files = operands[0], operands[1:]
    needle = pattern.casefold() if "i" in flags else pattern
    sources, errors = _sources(ctx, files)
    out: list[str] = []
    matched = False
    for name, text in sources:
        hits = []
        for number, line in enumerate(text.splitlines(), start=1):
            hay = line.casefold() if "i" in flags else line
            if (needle in hay) != ("v" in flags):
                hits.append((number, line))
        matched = matched or bool(hits)
        prefix = f"{name}:" if len(sources) > 1 else ""
        if "c" in flags:
            out.append(f"{prefix}{len(hits)}")
        else:
            out += [f"{prefix}{f'{n}:' if 'n' in flags else ''}{line}" for n, line in hits]
    err = _join([f"grep: {e}" for e in errors])
    return Outcome(_join(out), err, 2 if errors else (0 if matched else 1))


async def _wc(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    flags, files = parse_short(args, "lwc")
    shown = [key for key in "lwc" if key in flags] or ["l", "w", "c"]
    sources, errors = _sources(ctx, files)
    rows: list[str] = []
    totals = [0, 0, 0]
    padded = len(shown) > 1 or len(sources) > 1  # one number alone is printed bare

    def row(cells: list[str], label: str) -> str:
        return " ".join(c.rjust(7) if padded else c for c in cells) + label

    for name, text in sources:
        counts = {"l": text.count("\n"), "w": len(text.split()), "c": len(text.encode("utf-8"))}
        for index, key in enumerate("lwc"):
            totals[index] += counts[key]
        rows.append(row([str(counts[key]) for key in shown], f" {name}" if files else ""))
    if len(sources) > 1:
        rows.append(row([str(totals["lwc".index(key)]) for key in shown], " total"))
    return Outcome(_join(rows), _join([f"wc: {e}" for e in errors]), 1 if errors else 0)


def _count(args: Sequence[str], name: str) -> tuple[int, list[str]]:
    """``-n N`` or ``-N`` (default 10) and the operands."""
    count = 10
    operands: list[str] = []
    items = list(args)
    while items:
        item = items.pop(0)
        if item == "-n" and items:
            value = items.pop(0)
        elif item.startswith("-") and item[1:].isdigit():
            value = item[1:]
        else:
            operands.append(item)
            continue
        if not value.isdigit():
            raise UsageError(f"invalid number of lines: '{value}'")
        count = int(value)
    return count, operands


async def _head(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    count, files = _count(args, "head")
    sources, errors = _sources(ctx, files)
    out: list[str] = []
    for name, text in sources:
        if len(sources) > 1:
            out.append(f"==> {name} <==")
        out += text.splitlines()[:count]
    return Outcome(_join(out), _join([f"head: {e}" for e in errors]), 1 if errors else 0)


async def _tail(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    count, files = _count(args, "tail")
    sources, errors = _sources(ctx, files)
    out: list[str] = []
    for name, text in sources:
        if len(sources) > 1:
            out.append(f"==> {name} <==")
        lines = text.splitlines()
        out += lines[-count:] if count else []
    return Outcome(_join(out), _join([f"tail: {e}" for e in errors]), 1 if errors else 0)


async def _sort(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    flags, files = parse_short(args, "run")
    sources, errors = _sources(ctx, files)
    lines = [line for _, text in sources for line in text.splitlines()]

    def number(line: str) -> tuple[float, str]:
        head = line.split(None, 1)[0] if line.split() else ""
        try:
            return float(head), line
        except ValueError:
            return 0.0, line

    ordered = sorted(lines, key=number if "n" in flags else None)
    if "r" in flags:
        ordered.reverse()
    if "u" in flags:
        ordered = list(dict.fromkeys(ordered))
    return Outcome(_join(ordered), _join([f"sort: {e}" for e in errors]), 2 if errors else 0)


def commands() -> tuple[CommandSpec, ...]:
    return (
        CommandSpec(
            "grep",
            GROUP,
            "print the lines that contain some text (not a regular expression)",
            "grep [-i] [-v] [-c] [-n] text [file...]",
            _grep,
        ),
        CommandSpec(
            "wc", GROUP, "count lines, words and bytes", "wc [-l] [-w] [-c] [file...]", _wc
        ),
        CommandSpec("head", GROUP, "print the first lines", "head [-n N] [file...]", _head),
        CommandSpec("tail", GROUP, "print the last lines", "tail [-n N] [file...]", _tail),
        CommandSpec("sort", GROUP, "sort lines", "sort [-r] [-u] [-n] [file...]", _sort),
    )
