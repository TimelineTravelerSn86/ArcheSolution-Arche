"""Plain data of the diff module: derivations as read, and the shape of a diff."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from nixstudio.diff.textdiff import ValueDiff


# -- what is read -------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Derivation:
    id: str  # "<hash>-<name>.drv"
    path: str
    name: str  # "hello-2.12.1" (no .drv)
    pname: str
    version: str
    system: str
    builder: str
    args: tuple[str, ...]
    env: Mapping[str, str]
    outputs: Mapping[str, str]  # output name -> store path ("" when not recorded)
    input_drvs: Mapping[str, tuple[str, ...]]  # derivation id -> the outputs it uses
    input_srcs: tuple[str, ...]  # store paths (full) of sources copied into the store


@dataclass(frozen=True, slots=True)
class DerivationSet:
    derivations: Mapping[str, Derivation]
    store_dir: str
    roots: tuple[str, ...]  # ids no other derivation of the set depends on
    warnings: tuple[str, ...]


# -- what a diff of derivations says ------------------------------------------------------
@dataclass(frozen=True, slots=True)
class DrvRef:
    id: str
    path: str
    name: str
    pname: str
    version: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "path": self.path,
            "name": self.name,
            "pname": self.pname,
            "version": self.version,
        }


@dataclass(frozen=True, slots=True)
class EnvChange:
    key: str
    kind: str  # "added", "removed" or "changed"
    category: str  # "flags", "version", "source" or "other"
    only_hashes: bool  # the values differ only in store-path hashes: noise
    a: str | None
    b: str | None
    diff: ValueDiff | None  # for "changed"

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "kind": self.kind,
            "category": self.category,
            "only_hashes": self.only_hashes,
            "a": self.a,
            "b": self.b,
            "diff": self.diff.to_dict() if self.diff else None,
        }


@dataclass(frozen=True, slots=True)
class SourceChange:
    name: str  # the source's name without its hash
    kind: str  # "added", "removed" or "changed"
    a: str | None
    b: str | None

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "kind": self.kind, "a": self.a, "b": self.b}


@dataclass(frozen=True, slots=True)
class InputChange:
    pname: str
    kind: str  # "added", "removed", "upgraded", "downgraded", "rebuilt", "changed", "outputs"
    a: DrvRef | None
    b: DrvRef | None
    outputs_a: tuple[str, ...]
    outputs_b: tuple[str, ...]
    diff: DerivationDiff | None  # why it changed, when both derivations are in the data
    shared: bool  # the same pair was already explained elsewhere in this diff

    def to_dict(self) -> dict[str, Any]:
        return {
            "pname": self.pname,
            "kind": self.kind,
            "a": self.a.to_dict() if self.a else None,
            "b": self.b.to_dict() if self.b else None,
            "outputs_a": list(self.outputs_a),
            "outputs_b": list(self.outputs_b),
            "diff": self.diff.to_dict() if self.diff else None,
            "shared": self.shared,
        }


@dataclass(frozen=True, slots=True)
class DerivationDiff:
    a: DrvRef
    b: DrvRef
    identical: bool
    system: tuple[str, str] | None
    builder: ValueDiff | None
    args: ValueDiff | None
    outputs_added: tuple[str, ...]
    outputs_removed: tuple[str, ...]
    env: tuple[EnvChange, ...]
    sources: tuple[SourceChange, ...]
    inputs: tuple[InputChange, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "a": self.a.to_dict(),
            "b": self.b.to_dict(),
            "identical": self.identical,
            "system": list(self.system) if self.system else None,
            "builder": self.builder.to_dict() if self.builder else None,
            "args": self.args.to_dict() if self.args else None,
            "outputs_added": list(self.outputs_added),
            "outputs_removed": list(self.outputs_removed),
            "env": [change.to_dict() for change in self.env],
            "sources": [change.to_dict() for change in self.sources],
            "inputs": [change.to_dict() for change in self.inputs],
        }


@dataclass(frozen=True, slots=True)
class VersionChange:
    pname: str
    a: str
    b: str

    def to_dict(self) -> dict[str, Any]:
        return {"pname": self.pname, "from": self.a, "to": self.b}


@dataclass(frozen=True, slots=True)
class FlagChange:
    derivation: str  # which derivation's build flags
    key: str

    def to_dict(self) -> dict[str, Any]:
        return {"derivation": self.derivation, "key": self.key}


@dataclass(frozen=True, slots=True)
class DiffSummary:
    """The headline: what changed anywhere in the tree, in one place."""

    compared: int  # derivation pairs compared
    upgraded: tuple[VersionChange, ...]
    downgraded: tuple[VersionChange, ...]
    added: tuple[str, ...]
    removed: tuple[str, ...]
    rebuilt: int  # inputs identical but for something beneath them
    flags: tuple[FlagChange, ...]
    env_changed: int  # real environment changes (hash-only ones not counted)
    sources_changed: int
    stopped_early: bool  # a depth or size limit kept some inputs from being followed

    def to_dict(self) -> dict[str, Any]:
        return {
            "compared": self.compared,
            "upgraded": [v.to_dict() for v in self.upgraded],
            "downgraded": [v.to_dict() for v in self.downgraded],
            "added": list(self.added),
            "removed": list(self.removed),
            "rebuilt": self.rebuilt,
            "flags": [f.to_dict() for f in self.flags],
            "env_changed": self.env_changed,
            "sources_changed": self.sources_changed,
            "stopped_early": self.stopped_early,
        }


@dataclass(frozen=True, slots=True)
class DerivationDiffResult:
    root: DerivationDiff
    summary: DiffSummary
    warnings: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "root": self.root.to_dict(),
            "summary": self.summary.to_dict(),
            "warnings": list(self.warnings),
        }


# -- what a diff of closures says ---------------------------------------------------------
@dataclass(frozen=True, slots=True)
class PackageChange:
    pname: str
    kind: str  # "added", "removed", "changed" (versions differ) or "rebuilt" (same version)
    a_versions: tuple[str, ...]
    b_versions: tuple[str, ...]
    size_a: int
    size_b: int

    @property
    def delta(self) -> int:
        return self.size_b - self.size_a

    def to_dict(self) -> dict[str, Any]:
        return {
            "pname": self.pname,
            "kind": self.kind,
            "a_versions": list(self.a_versions),
            "b_versions": list(self.b_versions),
            "size_a": self.size_a,
            "size_b": self.size_b,
            "delta": self.delta,
        }


@dataclass(frozen=True, slots=True)
class ClosureDiff:
    changes: tuple[PackageChange, ...]  # biggest size change first
    paths_a: int
    paths_b: int
    size_a: int
    size_b: int
    unchanged: int
    warnings: tuple[str, ...]

    @property
    def delta(self) -> int:
        return self.size_b - self.size_a

    def to_dict(self) -> dict[str, Any]:
        counts: dict[str, int] = {}
        for change in self.changes:
            counts[change.kind] = counts.get(change.kind, 0) + 1
        return {
            "changes": [change.to_dict() for change in self.changes],
            "counts": {
                "added": counts.get("added", 0),
                "removed": counts.get("removed", 0),
                "changed": counts.get("changed", 0),
                "rebuilt": counts.get("rebuilt", 0),
                "unchanged": self.unchanged,
            },
            "paths_a": self.paths_a,
            "paths_b": self.paths_b,
            "size_a": self.size_a,
            "size_b": self.size_b,
            "delta": self.delta,
            "warnings": list(self.warnings),
        }


@dataclass(frozen=True, slots=True)
class DiffStatus:
    nix_available: bool
    samples: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {"nix_available": self.nix_available, "samples": list(self.samples)}
