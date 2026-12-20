"""The form of a system: what it *is*, as plain data.

Aristotle calls the form what makes a thing the thing it is. For a system built on Arche that is
not its source text. It is which extensions there are, what each offers and needs, the shape of
every contract between them, who is connected to whom, and which settings are reserved. Those
and nothing else: not the order of registration, not live configuration values, not the code
behind a contract. So:

    Proposition 9.1. The generation of a system is a function of its declarations. Registering
    the same extensions in another order, or rewriting code behind unchanged contracts, gives
    the same generation. Changing a declaration gives another.

A generation is named the way Nix names a store path: the SHA-256 of the canonical text, folded
to 160 bits and written in Nix's base-32.
"""

from __future__ import annotations

import enum
import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from arche.core import compress_hash, nix_base32


class ParameterKind(enum.StrEnum):
    POSITIONAL = "positional"  # positional only
    EITHER = "either"  # by position or by name
    ARGS = "args"
    KEYWORD = "keyword"  # by name only
    KWARGS = "kwargs"


@dataclass(frozen=True, slots=True)
class ParameterForm:
    name: str
    kind: ParameterKind = ParameterKind.EITHER
    default: bool = False
    type: str = ""

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"name": self.name, "kind": str(self.kind)}
        if self.default:
            out["default"] = True
        if self.type:
            out["type"] = self.type
        return out

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ParameterForm:
        return cls(
            str(data["name"]),
            ParameterKind(data["kind"]),
            bool(data.get("default", False)),
            str(data.get("type", "")),
        )


@dataclass(frozen=True, slots=True)
class MemberForm:
    """One public member of a contract. ``kind`` is a ``arche.core.Kind`` value."""

    kind: str
    parameters: tuple[ParameterForm, ...] = ()
    returns: str = ""  # for a property or attribute: the type of its value

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"kind": self.kind}
        if self.parameters:
            out["parameters"] = [p.to_dict() for p in self.parameters]
        if self.returns:
            out["returns"] = self.returns
        return out

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> MemberForm:
        parameters = tuple(ParameterForm.from_dict(p) for p in data.get("parameters", ()))
        return cls(str(data["kind"]), parameters, str(data.get("returns", "")))


@dataclass(frozen=True, slots=True)
class ExtensionForm:
    module: str
    version: str
    provides: tuple[str, ...] = ()
    requires: tuple[str, ...] = ()
    optional: tuple[str, ...] = ()
    deferred: tuple[str, ...] = ()
    #: contracts it serves on behalf of other modules (the settings extension serves every
    #: module's settings); they come and go with those modules, not with this one's version
    serves: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"module": self.module, "version": self.version}
        for key in ("provides", "serves", "requires", "optional", "deferred"):
            if values := getattr(self, key):
                out[key] = list(values)
        return out

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ExtensionForm:
        lists = {
            key: tuple(str(v) for v in data.get(key, ()))
            for key in ("provides", "serves", "requires", "optional", "deferred")
        }
        return cls(str(data["module"]), str(data["version"]), **lists)


@dataclass(frozen=True, slots=True, order=True)
class Connection:
    consumer: str
    protocol: str
    provider: str
    required: bool = False
    deferred: bool = False

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "consumer": self.consumer,
            "protocol": self.protocol,
            "provider": self.provider,
        }
        if self.required:
            out["required"] = True
        if self.deferred:
            out["deferred"] = True
        return out

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Connection:
        return cls(
            str(data["consumer"]),
            str(data["protocol"]),
            str(data["provider"]),
            bool(data.get("required", False)),
            bool(data.get("deferred", False)),
        )


@dataclass(frozen=True, slots=True)
class SettingForm:
    """A reserved setting: who reserves it and its default (never a live value)."""

    owner: str
    default: Any = None

    def to_dict(self) -> dict[str, Any]:
        return {"owner": self.owner, "default": self.default}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> SettingForm:
        return cls(str(data["owner"]), data["default"])


@dataclass(frozen=True)
class Form:
    extensions: Mapping[str, ExtensionForm] = field(default_factory=dict)
    contracts: Mapping[str, Mapping[str, MemberForm]] = field(default_factory=dict)
    connections: tuple[Connection, ...] = ()
    settings: Mapping[str, SettingForm] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Canonical plain data: every collection without a meaningful order is sorted."""
        return {
            "extensions": {n: e.to_dict() for n, e in sorted(self.extensions.items())},
            "contracts": {
                name: {m: form.to_dict() for m, form in sorted(members.items())}
                for name, members in sorted(self.contracts.items())
            },
            "connections": [c.to_dict() for c in sorted(self.connections)],
            "settings": {k: s.to_dict() for k, s in sorted(self.settings.items())},
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Form:
        return cls(
            {n: ExtensionForm.from_dict(e) for n, e in data["extensions"].items()},
            {
                name: {m: MemberForm.from_dict(form) for m, form in members.items()}
                for name, members in data["contracts"].items()
            },
            tuple(Connection.from_dict(c) for c in data["connections"]),
            {k: SettingForm.from_dict(s) for k, s in data["settings"].items()},
        )

    @property
    def generation(self) -> str:
        text = json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        digest = hashlib.sha256(text.encode()).digest()
        return f"{nix_base32(compress_hash(digest))}-arche"
