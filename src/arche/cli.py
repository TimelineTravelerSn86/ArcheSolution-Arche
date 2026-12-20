"""``python -m arche``: look at a system, and check it, from the command line.

    arche check  module:build_engine [--strict] [--json]   wire it, audit the seven principles
    arche plan   module:build_engine [--format text|json|mermaid|dot]
    arche contracts module:build_engine                    every protocol with its fingerprints
    arche shake  module:build_engine [--runs N] [--seed S]  find hidden order dependencies
    arche lint   PATH...                                   audit source files; imports nothing
    arche new    package.name [--src src] [--tests tests]  write a module with the anatomy

The form of a system (what it is; see ``arche.form``):

    arche lock    module:build_engine [--check] [--require-bumps]  write or verify arche.lock
    arche diff    OLD NEW [--strict]                       compare two lock files; imports nothing
    arche why     module:build_engine CONSUMER PROVIDER    the chain of dependencies between two
    arche closure module:build_engine NAME                 everything NAME needs to run
    arche impact  module:build_engine NAME...              what suffers if these fail

``module:build_engine`` names a function that returns an Engine, or an Engine itself.
Exit status: 0 all good, 1 the check failed, 2 the command could not run.
"""

from __future__ import annotations

import argparse
import difflib
import importlib
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TextIO

from arche.audit import AuditReport, audit_engine, audit_source, contract_table
from arche.engine import Engine, EngineError
from arche.engine.analysis import closure, what_if, why
from arche.engine.render import to_dot, to_mermaid
from arche.form import (
    DEFAULT_LOCK,
    Level,
    LockError,
    StaleFormatError,
    diff,
    read,
    snapshot,
    write,
)
from arche.scaffold import scaffold


class UsageError(Exception):
    pass


def load_engine(target: str) -> Engine:
    """Import ``module:attr`` and return the Engine it is, or that it builds."""
    module_name, _, attr = target.partition(":")
    if not module_name or not attr:
        raise UsageError(f"{target!r} is not of the form module:attribute")
    for extra in (Path.cwd(), Path.cwd() / "src"):
        if extra.is_dir() and str(extra) not in sys.path:
            sys.path.insert(0, str(extra))
    try:
        value = getattr(importlib.import_module(module_name), attr)
    except (ImportError, AttributeError) as error:
        raise UsageError(f"cannot load {target}: {error}") from error
    engine = value() if callable(value) and not isinstance(value, Engine) else value
    if not isinstance(engine, Engine):
        raise UsageError(f"{target} is not an Engine and does not build one")
    return engine


def load_factory(target: str):  # type: ignore[no-untyped-def]
    """Import ``module:function``; the function must build a new Engine on every call."""
    module_name, _, attr = target.partition(":")
    if not module_name or not attr:
        raise UsageError(f"{target!r} is not of the form module:attribute")
    load_engine(target)  # also puts the working directory on sys.path, and checks it builds one
    factory = getattr(importlib.import_module(module_name), attr)
    if not callable(factory) or isinstance(factory, Engine):
        raise UsageError(f"{target} must be a function that builds a new Engine each time")
    return factory


def _emit(out: TextIO, text: str) -> None:
    out.write(text if text.endswith("\n") else text + "\n")


def _verdict(report: AuditReport, strict: bool, as_json: bool, out: TextIO) -> int:
    ok = report.passes(strict=strict)
    if as_json:
        _emit(out, json.dumps({**report.to_dict(), "ok": ok}, indent=2))
    else:
        _emit(out, report.render())
        _emit(
            out,
            f"\n{len(report.errors)} error(s), {len(report.warnings)} warning(s): "
            f"{'ok' if ok else 'FAILED'}",
        )
    return 0 if ok else 1


def _plan_text(engine: Engine) -> str:
    plan = engine.wire()
    late = set(plan.late)
    lines = [
        f"{len(plan.order)} extensions, {len(plan.waves)} waves, {len(plan.edges)} connections"
    ]
    for index, wave in enumerate(plan.waves):
        lines.append(
            f"wave {index + 1}: " + ", ".join(f"{plan.order.index(n) + 1}.{n}" for n in wave)
        )
    for edge in plan.edges:
        kind = "required" if edge.required else "late" if edge in late else "optional"
        lines.append(
            f"  {edge.provider} -> {edge.consumer}  {edge.protocol.__qualname__}  ({kind})"
        )
    return "\n".join(lines)


def _lock(engine: Engine, args: argparse.Namespace, out: TextIO, err: TextIO) -> int:
    form, path = snapshot(engine), Path(args.file)
    again = f"`arche lock {args.target}`"
    if not path.exists():
        if args.check:
            _emit(err, f"arche: {path} does not exist; write it with {again}")
            return 2
        write(form, path)
        _emit(out, f"wrote {path}: generation {form.generation}")
        return 0
    try:
        old = read(path)
    except StaleFormatError as error:
        if args.check:
            _emit(err, f"arche: {error}")
            return 1
        write(form, path)
        _emit(out, f"wrote {path}, replacing one in an older format: {form.generation}")
        return 0
    if old.generation == form.generation:
        _emit(out, f"{path} is up to date: generation {form.generation}")
        return 0
    delta = diff(old, form)
    _emit(out, f"generation {old.generation} -> {form.generation}")
    _emit(out, delta.render())
    if args.check:
        _emit(err, f"arche: {path} is out of date; if this is intended, run {again} and commit")
        return 1
    if args.require_bumps and delta.unbumped:
        _emit(err, f"arche: {path} not written: raise the versions above first")
        return 1
    write(form, path)
    _emit(out, f"wrote {path}")
    return 0


def _known(engine: Engine, name: str) -> str:
    if name in engine.names:
        return name
    close = difflib.get_close_matches(name, engine.names, n=1)
    hint = f" (did you mean {close[0]}?)" if close else ""
    raise UsageError(f"no extension is called {name!r}{hint}")


def _query(engine: Engine, args: argparse.Namespace, out: TextIO) -> int:
    plan = engine.wire()
    if args.command == "why":
        consumer, provider = _known(engine, args.consumer), _known(engine, args.provider)
        chain = why(plan, consumer, provider)
        if chain is None:
            _emit(out, f"{consumer} does not depend on {provider}")
            return 1
        _emit(out, consumer)
        for depth, edge in enumerate(chain):
            how = "requires" if edge.required else "uses, when present,"
            later = " (only after start-up)" if edge.deferred else ""
            what = f"{how} {edge.protocol.__qualname__} from {edge.provider}{later}"
            _emit(out, f"{'   ' * depth}└─ {what}")
        return 0
    if args.command == "closure":
        name = _known(engine, args.name)
        for member in closure(plan, name, required_only=args.required_only):
            _emit(out, member)
        return 0
    impact = what_if(plan, [_known(engine, name) for name in args.names])
    if not impact:
        _emit(out, "nothing else is affected")
    for name, found in impact.items():
        _emit(out, f"{name:<24} {found.status} (because of {', '.join(found.blocked_by)})")
    return 0


def main(
    argv: Sequence[str] | None = None, out: TextIO | None = None, err: TextIO | None = None
) -> int:
    out, err = out or sys.stdout, err or sys.stderr
    parser = argparse.ArgumentParser(prog="arche", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "plan", "contracts"):
        p = sub.add_parser(name)
        p.add_argument("target", help="module:attribute (an Engine, or a function that builds one)")
        if name == "check":
            p.add_argument("--strict", action="store_true", help="warnings fail the check too")
            p.add_argument("--json", action="store_true")
            p.add_argument("--no-source", action="store_true", help="skip the source-file audit")
            p.add_argument(
                "--laws",
                action="store_true",
                help="also run behavioural laws (they call the services)",
            )
        if name == "plan":
            p.add_argument("--format", choices=("text", "json", "mermaid", "dot"), default="text")
    shk = sub.add_parser(
        "shake", help="start the system shuffled and jittered; find hidden order dependencies"
    )
    shk.add_argument("target", help="module:function that builds a NEW engine each call")
    shk.add_argument("--runs", type=int, default=12)
    shk.add_argument("--seed", type=int, default=0)
    shk.add_argument("--sequential", action="store_true", help="shuffle only, no concurrent start")
    lint = sub.add_parser("lint")
    lint.add_argument("paths", nargs="+")
    lint.add_argument("--strict", action="store_true")
    lint.add_argument("--json", action="store_true")
    new = sub.add_parser("new")
    new.add_argument("package")
    new.add_argument("--src", default="src")
    new.add_argument("--tests", default="tests")
    new.add_argument("--no-tests", action="store_true")
    new.add_argument("--force", action="store_true")
    for name in ("lock", "why", "closure", "impact"):
        p = sub.add_parser(name)
        p.add_argument("target", help="module:attribute (an Engine, or a function building one)")
        if name == "lock":
            p.add_argument("--file", default=DEFAULT_LOCK)
            p.add_argument("--check", action="store_true", help="write nothing; fail if stale")
            p.add_argument("--require-bumps", action="store_true", help="versions must move")
        if name == "why":
            p.add_argument("consumer")
            p.add_argument("provider")
        if name == "closure":
            p.add_argument("name")
            p.add_argument("--required-only", action="store_true")
        if name == "impact":
            p.add_argument("names", nargs="+")
    compare = sub.add_parser("diff")
    compare.add_argument("old")
    compare.add_argument("new")
    compare.add_argument("--strict", action="store_true", help="any change fails")
    try:
        args = parser.parse_args(argv)
    except SystemExit as stop:
        return int(stop.code or 0)
    try:
        if args.command == "lint":
            return _verdict(audit_source(*args.paths), args.strict, args.json, out)
        if args.command == "new":
            files = scaffold(
                args.package,
                src=Path(args.src),
                tests=None if args.no_tests else Path(args.tests),
                force=args.force,
            )
            for path in files:
                _emit(out, f"wrote {path}")
            return 0
        if args.command == "shake":
            import asyncio

            from arche.testing import shake

            factory = load_factory(args.target)
            report = asyncio.run(
                shake(factory, runs=args.runs, seed=args.seed, concurrent=not args.sequential)
            )
            _emit(out, report.render())
            return 0 if report.ok else 1
        if args.command == "diff":
            delta = diff(read(args.old), read(args.new))
            _emit(out, delta.render())
            return 1 if delta.of(Level.BREAKING) or (args.strict and delta.changes) else 0
        engine = load_engine(args.target)
        if args.command == "check":
            audit = audit_engine(engine, source=not args.no_source, laws=args.laws)
            return _verdict(audit, args.strict, args.json, out)
        try:
            engine.wire()
        except EngineError as error:
            _emit(err, f"wiring failed: {error}")
            return 1
        if args.command == "lock":
            return _lock(engine, args, out, err)
        if args.command in ("why", "closure", "impact"):
            return _query(engine, args, out)
        if args.command == "plan":
            plan = engine.wire()
            text = {
                "text": lambda: _plan_text(engine),
                "mermaid": lambda: to_mermaid(plan),
                "dot": lambda: to_dot(plan),
                "json": lambda: json.dumps(plan.to_dict(), indent=2),
            }
            _emit(out, text[args.format]())
        else:
            for row in contract_table(engine):
                left = f"{row['provider']:<24} {row['protocol']:<28}"
                _emit(out, f"{left} {row['contract']}  {row['strict']}")
        return 0
    except (UsageError, LockError, FileExistsError, ValueError) as error:
        _emit(err, f"arche: {error}")
        return 2
