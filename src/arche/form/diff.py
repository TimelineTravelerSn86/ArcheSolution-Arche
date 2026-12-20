"""What changed between two forms, how much it matters, and which versions must move.

``breaking``  something that worked may stop working
``added``     there is something new; nothing that worked stops working
``changed``   behaviour or wiring differs: worth a reviewer's eye

    Proposition 9.3. ``diff(a, b)`` reports nothing exactly when ``a`` and ``b`` have the same
    generation: no change to a system's form goes by unmentioned.
"""

from __future__ import annotations

import enum
from collections.abc import Iterator
from dataclasses import dataclass

from arche.form.compat import redirected, rejected_call
from arche.form.model import ExtensionForm, Form, MemberForm


class Level(enum.IntEnum):
    CHANGED = 1
    ADDED = 2
    BREAKING = 3


@dataclass(frozen=True, slots=True)
class Change:
    level: Level
    subject: str
    message: str
    extensions: tuple[str, ...] = ()  # whose version this concerns

    def __str__(self) -> str:
        return f"{self.level.name.lower():<9} {self.subject}: {self.message}"


@dataclass(frozen=True, slots=True)
class Verdict:
    """Has an extension's version moved far enough for what changed in it?"""

    extension: str
    before: str
    after: str
    level: Level
    minimum: str

    @property
    def ok(self) -> bool:
        return _numbers(self.after) >= _numbers(self.minimum)

    def __str__(self) -> str:
        return (
            f"{self.extension} {self.after} has {self.level.name.lower()} changes: release it "
            f"as {self.minimum} or later"
        )


@dataclass(frozen=True, slots=True)
class Delta:
    changes: tuple[Change, ...] = ()
    verdicts: tuple[Verdict, ...] = ()

    def of(self, level: Level) -> tuple[Change, ...]:
        return tuple(c for c in self.changes if c.level is level)

    @property
    def unbumped(self) -> tuple[Verdict, ...]:
        return tuple(v for v in self.verdicts if not v.ok)

    def render(self) -> str:
        if not self.changes:
            return "no change"
        rows = [str(c) for c in sorted(self.changes, key=lambda c: (-c.level, c.subject))]
        rows += [f"version   {v}" for v in self.unbumped]
        counts = ", ".join(f"{len(self.of(x))} {x.name.lower()}" for x in reversed(Level))
        return "\n".join([*rows, "", counts])


def _numbers(version: str) -> tuple[int, ...]:
    parts = version.split("+")[0].split("-")[0].split(".")
    return tuple(int(p) if p.isdigit() else 0 for p in (*parts, "0", "0")[:3])


def _minimum(version: str, level: Level) -> str:
    major, minor, patch = _numbers(version)
    if level is Level.BREAKING:  # before 1.0 the minor number carries breaking changes
        return f"{major + 1}.0.0" if major else f"0.{minor + 1}.0"
    if level is Level.ADDED and major:
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


def compare_member(old: MemberForm, new: MemberForm) -> Iterator[tuple[Level, str]]:
    if old.kind != new.kind:
        soft = old.kind == "property" and new.kind == "attribute"
        yield (Level.CHANGED if soft else Level.BREAKING), f"was {old.kind}, is now {new.kind}"
        return
    if call := rejected_call(old.parameters, new.parameters):
        yield Level.BREAKING, f"the call {call} was accepted and is now rejected"
    elif moved := redirected(old.parameters, new.parameters):
        yield Level.BREAKING, moved
    elif extra := rejected_call(new.parameters, old.parameters):
        yield Level.ADDED, f"now also accepts the call {extra}"
    elif [(p.name, p.kind, p.default) for p in old.parameters] != [
        (p.name, p.kind, p.default) for p in new.parameters
    ]:
        yield Level.CHANGED, "parameters are declared differently"
    types = {p.name: p.type for p in old.parameters}
    altered = [p.name for p in new.parameters if p.name in types and types[p.name] != p.type]
    if old.returns != new.returns:
        altered.append(f"return: {old.returns or '?'} -> {new.returns or '?'}")
    if altered:
        yield Level.CHANGED, f"declared types differ ({', '.join(altered)})"


def _short(contract: str) -> str:
    return contract.rsplit(":", 1)[-1]


def _dependencies(name: str, old: ExtensionForm, new: ExtensionForm) -> Iterator[Change]:
    def change(level: Level, contract: str, message: str) -> Change:
        return Change(level, f"{name} -> {_short(contract)}", message, (name,))

    for contract in sorted(set(old.provides) - set(new.provides)):
        yield change(Level.BREAKING, contract, "is no longer provided")
    for contract in sorted(set(new.provides) - set(old.provides)):
        yield change(Level.ADDED, contract, "is now provided")
    for contract in sorted(set(old.serves) - set(new.serves)):  # a consequence of other modules
        yield Change(Level.BREAKING, f"{name} -> {_short(contract)}", "is no longer served")
    for contract in sorted(set(new.serves) - set(old.serves)):
        yield Change(Level.ADDED, f"{name} -> {_short(contract)}", "is now served")
    before = {*old.requires, *old.optional}
    for contract in sorted(set(new.requires) - set(old.requires)):
        yield change(Level.BREAKING, contract, "is now required: it will not wire without it")
    for contract in sorted(set(new.optional) - before):
        yield change(Level.CHANGED, contract, "is now used when available")
    for contract in sorted(set(old.requires) & set(new.optional)):
        yield change(Level.ADDED, contract, "is no longer required")
    for contract in sorted(before - {*new.requires, *new.optional}):
        yield change(Level.CHANGED, contract, "is no longer used")
    for contract in sorted(set(old.deferred) ^ set(new.deferred)):
        if contract in new.optional and contract in old.optional:
            when = "only after start-up" if contract in new.deferred else "during start-up"
            yield change(Level.CHANGED, contract, f"is now used {when}")


def _changes(old: Form, new: Form) -> Iterator[Change]:
    for name in sorted(set(old.extensions) - set(new.extensions)):
        yield Change(Level.BREAKING, name, "extension removed")
    for name in sorted(set(new.extensions) - set(old.extensions)):
        yield Change(Level.ADDED, name, "extension added")
    for name in sorted(set(old.extensions) & set(new.extensions)):
        was_ext, now_ext = old.extensions[name], new.extensions[name]
        yield from _dependencies(name, was_ext, now_ext)
        if was_ext.module != now_ext.module:
            note = f"is now module {now_ext.module}, not {was_ext.module}"
            yield Change(Level.CHANGED, name, note, (name,))
        if was_ext.version != now_ext.version:
            note = f"version {was_ext.version} -> {now_ext.version}"
            yield Change(Level.CHANGED, name, note)

    for contract in sorted(set(old.contracts) & set(new.contracts)):
        declared = [n for n, e in new.extensions.items() if contract in e.provides]
        if not declared:  # served on behalf of others: the modules that name it own it
            declared = [
                n for n, e in new.extensions.items() if contract in (*e.requires, *e.optional)
            ]
        owners = tuple(declared)
        was, now = old.contracts[contract], new.contracts[contract]
        for member in sorted(set(was) | set(now)):
            subject = f"{_short(contract)}.{member}"
            if member not in now:
                yield Change(Level.BREAKING, subject, "removed", owners)
            elif member not in was:
                note = "new; every other implementation (and test fake) must add it"
                yield Change(Level.ADDED, subject, note, owners)
            else:
                for level, message in compare_member(was[member], now[member]):
                    yield Change(level, subject, message, owners)

    for key in sorted(set(old.settings) | set(new.settings)):
        before, after = old.settings.get(key), new.settings.get(key)
        if before is None and after is not None:
            yield Change(Level.ADDED, f"setting {key}", "new", (after.owner,))
        elif after is None and before is not None:
            note = "removed: configuration that sets it is now ignored"
            yield Change(Level.BREAKING, f"setting {key}", note, (before.owner,))
        elif before and after:
            if before.default != after.default or type(before.default) is not type(after.default):
                note = f"default {before.default!r} -> {after.default!r}"
                yield Change(Level.CHANGED, f"setting {key}", note, (after.owner,))
            if before.owner != after.owner:
                note = f"moved from {before.owner} to {after.owner}"
                yield Change(Level.CHANGED, f"setting {key}", note)

    # connections of dependencies declared on both sides; the others follow from those changes
    then = {(c.consumer, c.protocol): c.provider for c in old.connections}
    today = {(c.consumer, c.protocol): c.provider for c in new.connections}
    for consumer, contract in sorted(set(then) | set(today)):
        sides = [f.extensions.get(consumer) for f in (old, new)]
        if not all(e and contract in (*e.requires, *e.optional) for e in sides):
            continue
        source, target = then.get((consumer, contract)), today.get((consumer, contract))
        if source != target:
            note = (
                f"now comes from {target}"
                if source is None
                else f"no longer comes from {source}"
                if target is None
                else f"now comes from {target}, not {source}"
            )
            subject = f"{consumer} -> {_short(contract)}"
            yield Change(Level.CHANGED, subject, note, (consumer,))


def diff(old: Form, new: Form) -> Delta:
    changes = tuple(_changes(old, new))
    verdicts = []
    for name in sorted(set(old.extensions) & set(new.extensions)):
        levels = [c.level for c in changes if name in c.extensions]
        if levels:
            before, after = old.extensions[name].version, new.extensions[name].version
            level = max(levels)
            verdicts.append(Verdict(name, before, after, level, _minimum(before, level)))
    return Delta(changes, tuple(verdicts))
