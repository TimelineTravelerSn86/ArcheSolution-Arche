"""Plain data of the closure module: what was read, no analysis yet."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class SourceSpec:
    """Where a closure comes from: ``json`` (the text of ``nix path-info --json`` output, or
    its parsed form) wins; otherwise ``path`` names something to ask nix about (a store path, a
    symlink into the store, an installable) or ``sample:<name>`` for a built-in sample."""

    json: str | list[Any] | dict[str, Any] | None = None
    path: str | None = None


@dataclass(frozen=True, slots=True)
class Package:
    """One store path of a closure."""

    id: str  # "<hash>-<name>", what identifies it
    path: str
    hash: str
    name: str  # "glibc-2.38-27"
    pname: str  # "glibc"
    version: str  # "2.38-27"
    size: int  # NAR size in bytes
    references: tuple[str, ...]  # ids of the *other* paths in this closure it refers to
    self_reference: bool
    missing: tuple[str, ...]  # paths it refers to that the data does not contain
    deriver: str | None


@dataclass(frozen=True, slots=True)
class Closure:
    packages: Mapping[str, Package]
    store_dir: str
    fingerprint: str  # identifies the content, not how the JSON was formatted
    warnings: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class NodeInfo:
    """What the inspection sidebar shows about one package."""

    id: str
    path: str
    hash: str
    name: str
    pname: str
    version: str
    size: int  # own NAR size
    closure_size: int  # NAR size of everything it needs, itself included
    closure_count: int  # how many paths that is, itself included
    references: int  # direct dependencies
    referrers: int  # direct dependents
    depth: int  # layer: the longest way down from a root
    in_cycle: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "path": self.path,
            "hash": self.hash,
            "name": self.name,
            "pname": self.pname,
            "version": self.version,
            "size": self.size,
            "closure_size": self.closure_size,
            "closure_count": self.closure_count,
            "references": self.references,
            "referrers": self.referrers,
            "depth": self.depth,
            "in_cycle": self.in_cycle,
        }


@dataclass(frozen=True, slots=True)
class NodeDetail:
    node: NodeInfo
    references: tuple[NodeInfo, ...]  # heaviest first
    referrers: tuple[NodeInfo, ...]
    why: tuple[NodeInfo, ...]  # a shortest chain from a root down to this package
    deriver: str | None
    missing: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "node": self.node.to_dict(),
            "references": [n.to_dict() for n in self.references],
            "referrers": [n.to_dict() for n in self.referrers],
            "why": [n.to_dict() for n in self.why],
            "deriver": self.deriver,
            "missing": list(self.missing),
        }


@dataclass(frozen=True, slots=True)
class WeightItem:
    key: str  # package id, or pname when grouped
    name: str
    size: int
    percent: float
    count: int  # how many store paths this item stands for

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "name": self.name,
            "size": self.size,
            "percent": self.percent,
            "count": self.count,
        }


@dataclass(frozen=True, slots=True)
class Weights:
    """Where the bytes are: the heaviest items and everything else lumped together."""

    total: int
    items: tuple[WeightItem, ...]
    other: WeightItem | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "total": self.total,
            "items": [item.to_dict() for item in self.items],
            "other": self.other.to_dict() if self.other else None,
        }


@dataclass(frozen=True, slots=True)
class ClosureStatus:
    nix_available: bool
    installables_allowed: bool
    samples: tuple[str, ...]
    cached: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "nix_available": self.nix_available,
            "installables_allowed": self.installables_allowed,
            "samples": list(self.samples),
            "cached": self.cached,
        }
