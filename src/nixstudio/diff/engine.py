"""The diff engines: two derivations (and, recursively, why their inputs changed), and two
closures. Pure functions over parsed data; nothing here reads a file or runs a program.

A derivation diff answers "why are these different builds?" the way ``nix-diff`` does, and sorts
the answer into what a person looks for: a changed version or source, changed build flags, an
upgraded or added or removed input, and, below those, inputs that were merely rebuilt because
something beneath them changed. Store-path hashes change whenever anything beneath them does, so
a value that differs *only* in hashes is marked ``only_hashes`` instead of being reported as a
real change.
"""

from __future__ import annotations

import functools
from dataclasses import dataclass, field

from nixstudio.closure import Closure, Package
from nixstudio.diff.errors import DerivationNotFoundError
from nixstudio.diff.models import (
    ClosureDiff,
    Derivation,
    DerivationDiff,
    DerivationDiffResult,
    DerivationSet,
    DiffSummary,
    DrvRef,
    EnvChange,
    FlagChange,
    InputChange,
    PackageChange,
    SourceChange,
    VersionChange,
)
from nixstudio.diff.textdiff import ValueDiff, diff_value, normalize_hashes
from nixstudio.nix import compare_versions, parse_store_path

_CATEGORY_RANK = {"flags": 0, "version": 1, "source": 2, "other": 3}
_KIND_RANK = {
    "upgraded": 0,
    "downgraded": 1,
    "changed": 2,
    "added": 3,
    "removed": 4,
    "outputs": 5,
    "rebuilt": 6,
}


@dataclass(frozen=True, slots=True)
class DiffOptions:
    max_depth: int = 6
    max_nodes: int = 300
    context: int = 3
    max_value_chars: int = 20_000
    flag_keys: frozenset[str] = field(default_factory=frozenset)


def parse_flag_keys(text: str) -> frozenset[str]:
    return frozenset(part.strip() for part in text.split(",") if part.strip())


# -- derivations --------------------------------------------------------------------------
def pick_root(derivations: DerivationSet, wanted: str | None, side: str = "") -> Derivation:
    """The derivation to diff: the one asked for, the only one, or the only top-level one."""
    label = f" in {side}" if side else ""
    found = derivations.derivations
    if wanted:
        key = wanted.rsplit("/", 1)[-1]
        if key in found:
            return found[key]
        matches = [
            d for d in found.values() if key in (d.name, d.name + ".drv", d.id[:32], d.pname)
        ]
        if len(matches) == 1:
            return matches[0]
        if matches:
            names = ", ".join(d.name for d in matches[:5])
            raise DerivationNotFoundError(f"{wanted!r}{label} is ambiguous: it matches {names}")
        raise DerivationNotFoundError(f"no derivation {wanted!r}{label}")
    if len(found) == 1:
        return next(iter(found.values()))
    if len(derivations.roots) == 1:
        return found[derivations.roots[0]]
    names = ", ".join(found[r].name for r in derivations.roots[:6])
    raise DerivationNotFoundError(
        f"the data{label} has {len(derivations.roots)} top-level derivations ({names}): "
        "say which one to compare"
    )


def diff_derivations(
    a: DerivationSet,
    b: DerivationSet,
    *,
    root_a: str | None = None,
    root_b: str | None = None,
    recursive: bool = True,
    options: DiffOptions | None = None,
) -> DerivationDiffResult:
    options = options or DiffOptions()
    differ = _Differ(a, b, options, recursive)
    root = differ.derivation(pick_root(a, root_a, "A"), pick_root(b, root_b, "B"), 0)
    warnings = [f"A: {w}" for w in a.warnings] + [f"B: {w}" for w in b.warnings]
    return DerivationDiffResult(root, _summarize(root, differ), tuple(warnings))


def _ref(d: Derivation) -> DrvRef:
    return DrvRef(d.id, d.path, d.name, d.pname, d.version)


class _Differ:
    def __init__(self, a: DerivationSet, b: DerivationSet, options: DiffOptions, recursive: bool):
        self.a, self.b, self.options, self.recursive = a, b, options, recursive
        self.seen: set[tuple[str, str]] = set()  # explained, or claimed, higher up
        self.compared = 0
        self.stopped = False

    def derivation(self, a: Derivation, b: Derivation, depth: int) -> DerivationDiff:
        self.seen.add((a.id, b.id))
        self.compared += 1
        if a.id == b.id:
            return DerivationDiff(_ref(a), _ref(b), True, None, None, None, (), (), (), (), ())
        return DerivationDiff(
            a=_ref(a),
            b=_ref(b),
            identical=False,
            system=(a.system, b.system) if a.system != b.system else None,
            builder=self._value(a.builder, b.builder),
            args=self._value("\n".join(a.args), "\n".join(b.args)) if a.args != b.args else None,
            outputs_added=tuple(sorted(set(b.outputs) - set(a.outputs))),
            outputs_removed=tuple(sorted(set(a.outputs) - set(b.outputs))),
            env=self._env(a, b),
            sources=self._sources(a, b),
            inputs=self._inputs(a, b, depth),
        )

    def _value(self, a: str, b: str) -> ValueDiff | None:
        if a == b:
            return None
        return diff_value(
            a, b, context=self.options.context, max_chars=self.options.max_value_chars
        )

    def _env(self, a: Derivation, b: Derivation) -> tuple[EnvChange, ...]:
        changes = []
        for key in sorted(set(a.env) | set(b.env)):
            old, new = a.env.get(key), b.env.get(key)
            if old == new:
                continue
            limit = self.options.max_value_chars
            category = self._category(key)
            if old is None or new is None:
                kind = "added" if old is None else "removed"
                changes.append(
                    EnvChange(
                        key,
                        kind,
                        category,
                        False,
                        None if old is None else old[:limit],
                        None if new is None else new[:limit],
                        None,
                    )
                )
                continue
            only_hashes = normalize_hashes(old) == normalize_hashes(new)
            diff = diff_value(old, new, context=self.options.context, max_chars=limit)
            changes.append(
                EnvChange(key, "changed", category, only_hashes, old[:limit], new[:limit], diff)
            )
        changes.sort(key=lambda c: (c.only_hashes, _CATEGORY_RANK[c.category], c.key))
        return tuple(changes)

    def _category(self, key: str) -> str:
        if key in self.options.flag_keys:
            return "flags"
        if key in ("name", "pname", "version"):
            return "version"
        if key in ("src", "srcs", "patches"):
            return "source"
        return "other"

    @staticmethod
    def _sources(a: Derivation, b: Derivation) -> tuple[SourceChange, ...]:
        def named(paths: tuple[str, ...]) -> dict[str, str]:
            found = {}
            for path in paths:
                parsed = parse_store_path(path)
                found[parsed.name if parsed else path] = path
            return found

        old, new = named(a.input_srcs), named(b.input_srcs)
        changes = []
        for name in sorted(set(old) | set(new)):
            if name not in new:
                changes.append(SourceChange(name, "removed", old[name], None))
            elif name not in old:
                changes.append(SourceChange(name, "added", None, new[name]))
            elif old[name] != new[name]:
                changes.append(SourceChange(name, "changed", old[name], new[name]))
        return tuple(changes)

    def _inputs(self, a: Derivation, b: Derivation, depth: int) -> tuple[InputChange, ...]:
        old, new = _by_pname(a), _by_pname(b)
        changes: list[InputChange] = []
        pairs: list[tuple[str, str]] = []
        for pname in sorted(set(old) | set(new)):
            ids_a, ids_b = old.get(pname, []), new.get(pname, [])
            for same in (i for i in ids_a if i in ids_b):
                if set(a.input_drvs[same]) != set(b.input_drvs[same]):
                    ref = self._input_ref(a, same)
                    changes.append(
                        InputChange(
                            pname,
                            "outputs",
                            ref,
                            ref,
                            a.input_drvs[same],
                            b.input_drvs[same],
                            None,
                            False,
                        )
                    )
            left = [i for i in ids_a if i not in ids_b]
            right = [i for i in ids_b if i not in ids_a]
            pairs.extend(zip(left, right, strict=False))
            for ia in left[len(right) :]:
                ref = self._input_ref(a, ia)
                changes.append(
                    InputChange(pname, "removed", ref, None, a.input_drvs[ia], (), None, False)
                )
            for ib in right[len(left) :]:
                ref = self._input_ref(b, ib)
                changes.append(
                    InputChange(pname, "added", None, ref, (), b.input_drvs[ib], None, False)
                )
        # Claim every pair of this level before explaining any of them, so a pair is explained
        # at the level nearest the root (the glibc upgrade under hello, not under gcc-wrapper).
        fresh = [pair for pair in pairs if pair not in self.seen]
        self.seen.update(fresh)
        for ia, ib in pairs:
            changes.append(self._paired(a, b, ia, ib, depth, explain=(ia, ib) in fresh))
        changes.sort(key=lambda c: (_KIND_RANK[c.kind], c.pname))
        return tuple(changes)

    def _paired(
        self, a: Derivation, b: Derivation, ia: str, ib: str, depth: int, *, explain: bool
    ) -> InputChange:
        ref_a, ref_b = self._input_ref(a, ia), self._input_ref(b, ib)
        order = compare_versions(ref_a.version, ref_b.version)
        kind = (
            "rebuilt"
            if ref_a.version == ref_b.version
            else ("upgraded" if order < 0 else "downgraded" if order > 0 else "changed")
        )
        nested: DerivationDiff | None = None
        shared = False
        known = ia in self.a.derivations and ib in self.b.derivations
        if self.recursive and known:
            if not explain:
                shared = True
            elif depth + 1 >= self.options.max_depth or self.compared >= self.options.max_nodes:
                self.stopped = True
            else:
                nested = self.derivation(self.a.derivations[ia], self.b.derivations[ib], depth + 1)
        return InputChange(
            ref_a.pname, kind, ref_a, ref_b, a.input_drvs[ia], b.input_drvs[ib], nested, shared
        )

    def _input_ref(self, owner: Derivation, drv_id: str) -> DrvRef:
        parsed = parse_store_path(drv_id)
        known = self.a.derivations.get(drv_id) or self.b.derivations.get(drv_id)
        if known is not None:
            return _ref(known)
        pname, version = parsed.package if parsed else (drv_id, "")
        name = parsed.name[: -len(".drv")] if parsed else drv_id
        store = self.a.store_dir if drv_id in owner.input_drvs else self.b.store_dir
        return DrvRef(drv_id, f"{store}/{drv_id}", name, pname, version)


def _by_pname(derivation: Derivation) -> dict[str, list[str]]:
    grouped: dict[str, list[str]] = {}
    for drv_id in derivation.input_drvs:
        parsed = parse_store_path(drv_id)
        pname = parsed.package[0] if parsed else drv_id
        grouped.setdefault(pname, []).append(drv_id)
    return grouped


def _summarize(root: DerivationDiff, differ: _Differ) -> DiffSummary:
    upgraded: dict[tuple[str, str, str], VersionChange] = {}
    downgraded: dict[tuple[str, str, str], VersionChange] = {}
    added: dict[str, None] = {}
    removed: dict[str, None] = {}
    rebuilt: set[tuple[str, str]] = set()
    flags: list[FlagChange] = []
    counts = {"env": 0, "sources": 0}

    def walk(diff: DerivationDiff) -> None:
        for change in diff.env:
            if not change.only_hashes:
                counts["env"] += 1
                if change.category == "flags":
                    flags.append(FlagChange(diff.b.name, change.key))
        counts["sources"] += len(diff.sources)
        for item in diff.inputs:
            a, b = item.a, item.b
            if item.kind in ("upgraded", "downgraded", "changed") and a and b:
                target = downgraded if item.kind == "downgraded" else upgraded
                target[(item.pname, a.version, b.version)] = VersionChange(
                    item.pname, a.version, b.version
                )
            elif item.kind == "added" and b:
                added[b.name] = None
            elif item.kind == "removed" and a:
                removed[a.name] = None
            elif item.kind == "rebuilt" and a and b:
                rebuilt.add((a.id, b.id))
            if item.diff is not None:
                walk(item.diff)

    walk(root)
    return DiffSummary(
        compared=differ.compared,
        upgraded=tuple(upgraded.values()),
        downgraded=tuple(downgraded.values()),
        added=tuple(added),
        removed=tuple(removed),
        rebuilt=len(rebuilt),
        flags=tuple(flags),
        env_changed=counts["env"],
        sources_changed=counts["sources"],
        stopped_early=differ.stopped,
    )


# -- closures -----------------------------------------------------------------------------
def diff_closures(a: Closure, b: Closure) -> ClosureDiff:
    """What a change added, removed, upgraded or merely rebuilt, by package name, with how much
    each moved the total size (like ``nix store diff-closures``)."""
    old, new = _by_pname_closure(a), _by_pname_closure(b)
    changes: list[PackageChange] = []
    unchanged = 0
    for pname in sorted(set(old) | set(new)):
        left, right = old.get(pname, []), new.get(pname, [])
        ids_left, ids_right = {p.id for p in left}, {p.id for p in right}
        unchanged += len(ids_left & ids_right)
        if ids_left == ids_right:
            continue
        versions_a, versions_b = _versions(left), _versions(right)
        kind = (
            "added"
            if not left
            else "removed"
            if not right
            else "changed"
            if set(versions_a) != set(versions_b)
            else "rebuilt"
        )
        changes.append(
            PackageChange(
                pname,
                kind,
                versions_a,
                versions_b,
                sum(p.size for p in left),
                sum(p.size for p in right),
            )
        )
    changes.sort(key=lambda c: (-abs(c.delta), c.pname))
    warnings = [f"A: {w}" for w in a.warnings] + [f"B: {w}" for w in b.warnings]
    return ClosureDiff(
        tuple(changes),
        len(a.packages),
        len(b.packages),
        sum(p.size for p in a.packages.values()),
        sum(p.size for p in b.packages.values()),
        unchanged,
        tuple(warnings),
    )


def _by_pname_closure(closure: Closure) -> dict[str, list[Package]]:
    grouped: dict[str, list[Package]] = {}
    for package in closure.packages.values():
        grouped.setdefault(package.pname, []).append(package)
    return grouped


def _versions(packages: list[Package]) -> tuple[str, ...]:
    found = {p.version for p in packages}
    return tuple(sorted(found, key=functools.cmp_to_key(compare_versions)))
