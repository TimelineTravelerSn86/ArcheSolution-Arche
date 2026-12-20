"""How arche modules find each other: contracts, handles and the connector base class."""

from __future__ import annotations

import base64
import hashlib
import json
import typing
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Mapping
from dataclasses import asdict, dataclass
from typing import ClassVar

from arche.core.descriptors import SettingsView
from arche.core.health import Health


def protocol_members(protocol: type) -> frozenset[str]:
    """Public member names of a Protocol class."""
    getter = getattr(typing, "get_protocol_members", None)  # Python 3.13+
    names = getter(protocol) if getter else getattr(protocol, "__protocol_attrs__", ())
    return frozenset(n for n in names if not n.startswith("_"))


def contract_of(protocol: type) -> str:
    """Short fingerprint of a Protocol's public surface.

    It changes when members are added, removed or renamed, so two modules can check they
    were built against the same contract.
    """
    payload = f"{protocol.__qualname__}:{','.join(sorted(protocol_members(protocol)))}"
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


@dataclass(frozen=True, slots=True)
class Handle:
    """Identity of one provided service. Not a secret: a compatibility label."""

    module: str
    version: str
    protocol: str
    contract: str

    def to_token(self) -> str:
        raw = json.dumps(asdict(self), sort_keys=True, separators=(",", ":")).encode()
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    @classmethod
    def from_token(cls, token: str) -> Handle:
        padded = token + "=" * (-len(token) % 4)
        return cls(**json.loads(base64.urlsafe_b64decode(padded)))

    def accepts(self, protocol: type) -> bool:
        """True if ``protocol`` is the one this handle was issued for, with the same surface."""
        return self.protocol == protocol.__qualname__ and self.contract == contract_of(protocol)


@dataclass(frozen=True, slots=True)
class ModuleSpec:
    """What a module offers and needs. A future registry reads this to wire modules together."""

    name: str
    version: str
    provides: tuple[type, ...] = ()
    requires: tuple[type, ...] = ()
    optional: tuple[type, ...] = ()
    #: Optional dependencies that are only *used after start-up* (when serving a request), never
    #: while ``start()`` or ``stop()`` runs. The Engine still connects them, but a concurrent
    #: start-up does not make this module wait for their providers to start. Declaring one that
    #: is really used during start-up is a bug that ``arche shake`` exists to find.
    deferred: tuple[type, ...] = ()

    def __post_init__(self) -> None:
        both = [p for p in self.requires if p in self.optional]
        if both:
            names = ", ".join(getattr(p, "__qualname__", repr(p)) for p in both)
            raise ValueError(f"{self.name}: {names} is both required and optional; choose one")
        stray = [p for p in self.deferred if p not in self.optional]
        if stray:
            names = ", ".join(getattr(p, "__qualname__", repr(p)) for p in stray)
            raise ValueError(
                f"{self.name}: deferred must be a subset of optional, but {names} is not optional"
            )

    def handles(self) -> tuple[Handle, ...]:
        return tuple(
            Handle(self.name, self.version, p.__qualname__, contract_of(p)) for p in self.provides
        )


class Connector(ABC):
    """Both sides of a port: offers services to others and receives services it needs."""

    spec: ClassVar[ModuleSpec]
    #: Settings this module reserves, as ``(view class, protocol or None)``. An engine hands
    #: them to whichever module can register them (see ``add_sections`` on ``SettingsApi``).
    sections: ClassVar[tuple[tuple[type[SettingsView], type | None], ...]] = ()

    @abstractmethod
    def provided(self) -> Mapping[type, object]:
        """Services this module offers, keyed by protocol."""

    @abstractmethod
    def connect(self, dependencies: Mapping[type, object]) -> None:
        """Receive services from other modules, keyed by protocol."""

    def handles(self) -> tuple[Handle, ...]:
        return self.spec.handles()

    def offers(self) -> tuple[type, ...]:
        """Protocols ``provided()`` will contain. Override when they depend on configuration."""
        return self.spec.provides

    # Lifecycle hooks, called by an engine. Each may be a plain method or ``async def``.
    def start(self) -> Awaitable[None] | None:
        """Acquire resources (connections, threads). Runs after every dependency has started."""
        return None

    def stop(self) -> Awaitable[None] | None:
        """Release resources. Runs before the modules this one depends on stop."""
        return None

    def health(self) -> Health | Awaitable[Health]:
        return Health()

    def missing(self, dependencies: Mapping[type, object]) -> tuple[type, ...]:
        """Required protocols that ``dependencies`` does not supply."""
        return tuple(p for p in self.spec.requires if p not in dependencies)
