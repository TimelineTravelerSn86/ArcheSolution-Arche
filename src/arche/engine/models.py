"""Plain data the engine passes around."""

from __future__ import annotations

import enum
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from arche.core import Health, Status, Violation


class EngineState(enum.StrEnum):
    NEW = "new"
    WIRED = "wired"
    STARTING = "starting"
    STARTED = "started"
    STOPPING = "stopping"
    STOPPED = "stopped"
    FAILED = "failed"


class ExtensionState(enum.StrEnum):
    REGISTERED = "registered"
    WIRED = "wired"
    STARTED = "started"
    STOPPED = "stopped"
    FAILED = "failed"


class EventKind(enum.StrEnum):
    WIRED = "wired"
    STARTING = "starting"
    STARTED = "started"
    STOPPING = "stopping"
    STOPPED = "stopped"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class Edge:
    """``consumer`` receives ``protocol`` from ``provider``."""

    consumer: str
    provider: str
    protocol: type
    required: bool
    #: Optional and only used after start-up (``ModuleSpec.deferred``): connected, but it does
    #: not order the start of consumer and provider.
    deferred: bool = False


@dataclass(frozen=True, slots=True)
class Plan:
    """How the extensions are wired. ``order`` lists providers before their consumers;
    ``late`` holds optional connections whose provider came after the consumer, so they are
    made once both exist.

    ``waves`` groups ``order`` into layers that may start at the same time: every connection
    that is not late points from an earlier wave to a later one, so within a wave no extension
    needs another. The number of waves is the length of the longest chain of dependencies, the
    least number of sequential steps any start-up needs (see ``docs/arche/principles.md``).
    """

    order: tuple[str, ...]
    edges: tuple[Edge, ...]
    late: tuple[Edge, ...]
    waves: tuple[tuple[str, ...], ...] = ()
    #: The layering that counts *every* connection, deferred ones included. Start-up may use
    #: the relaxed ``waves``; stopping must not, because a consumer's ``stop()`` may still use
    #: a provider, so extensions stop in the reverse of this layering. Equal to ``waves`` when
    #: nothing is deferred.
    full_waves: tuple[tuple[str, ...], ...] = ()

    def wave_of(self, name: str) -> int:
        """Index of the wave ``name`` starts in (``KeyError`` for an unknown extension)."""
        for index, wave in enumerate(self.waves):
            if name in wave:
                return index
        raise KeyError(name)

    def to_dict(self) -> dict[str, Any]:
        """The plan as plain data: stable, sorted where order carries no meaning."""
        late = set(self.late)
        return {
            "order": list(self.order),
            "waves": [list(wave) for wave in self.waves],
            "edges": [
                {
                    "consumer": e.consumer,
                    "provider": e.provider,
                    "protocol": getattr(e.protocol, "__qualname__", repr(e.protocol)),
                    "required": e.required,
                    "late": e in late,
                    "deferred": e.deferred,
                }
                for e in self.edges
            ],
        }


@dataclass(frozen=True, slots=True)
class ContractIssue:
    """A service that does not have the shape of the protocol it was registered under."""

    extension: str
    protocol: type
    violations: tuple[Violation, ...]


@dataclass(frozen=True, slots=True)
class Node:
    """What the resolver needs to know about one extension."""

    name: str
    provides: tuple[type, ...] = ()
    requires: tuple[type, ...] = ()
    optional: tuple[type, ...] = ()
    bind: Mapping[type, str] = field(default_factory=dict)
    deferred: tuple[type, ...] = ()


@dataclass(frozen=True, slots=True)
class ExtensionInfo:
    name: str
    module: str
    version: str
    state: ExtensionState
    provides: tuple[str, ...]
    requires: tuple[str, ...]
    optional: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "module": self.module,
            "version": self.version,
            "state": str(self.state),
            "provides": list(self.provides),
            "requires": list(self.requires),
            "optional": list(self.optional),
        }


@dataclass(frozen=True, slots=True)
class Impact:
    """What an extension's own health does not show: it works, but something it depends on
    does not. ``status`` is its effective status; ``blocked_by`` names the providers that
    caused it."""

    status: Status
    blocked_by: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class HealthReport:
    """The engine's state and every started extension's health. ``status`` is the worst one.

    ``impact`` maps an extension to its *effective* status when that is worse than the one it
    reported itself, because a provider it needs is unhealthy (``arche.engine.analysis``). It
    is empty for a healthy system, and it never changes ``status``.
    """

    status: Status
    state: EngineState
    components: Mapping[str, Health]
    impact: Mapping[str, Impact] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status is Status.OK

    def effective(self, name: str) -> Status:
        """``name``'s effective status: what it reported, or worse if a provider is failing."""
        if name in self.impact:
            return self.impact[name].status
        return self.components[name].status

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "status": str(self.status),
            "state": str(self.state),
            "components": {name: h.to_dict() for name, h in self.components.items()},
        }
        if self.impact:  # absent when healthy, so a healthy report is unchanged
            out["impact"] = {
                name: {"status": str(i.status), "blocked_by": list(i.blocked_by)}
                for name, i in self.impact.items()
            }
        return out


@dataclass(frozen=True, slots=True)
class LifecycleEvent:
    """One step of wiring, starting or stopping. ``duration`` (seconds) is how long the step
    took; it is set on the event that ends a start or stop hook (``STARTED``, ``STOPPED`` and
    ``FAILED``) and is ``None`` otherwise."""

    kind: EventKind
    extension: str | None
    timestamp: float
    error: BaseException | None = None
    duration: float | None = None


@dataclass(frozen=True, slots=True)
class StartupProfile:
    """Where start-up time went.

    ``total`` is the wall-clock time of ``start()``; ``serial`` is the sum of every
    extension's own start time (what a strictly sequential start-up would cost);
    ``critical_path`` is the chain of dependent extensions whose start times add up to the
    most, and ``critical_time`` is that sum. No order of starting can beat ``critical_time``,
    so ``total / critical_time`` says how much room is left.
    """

    total: float
    serial: float
    durations: Mapping[str, float]
    critical_path: tuple[str, ...]
    critical_time: float

    @property
    def speedup(self) -> float:
        """``serial / total``: 1.0 for a sequential start, more when starts overlapped."""
        return self.serial / self.total if self.total > 0 else 1.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "total": self.total,
            "serial": self.serial,
            "critical_time": self.critical_time,
            "critical_path": list(self.critical_path),
            "durations": dict(self.durations),
        }
