"""Exceptions of the engine."""

from __future__ import annotations


def _label(protocol: object) -> str:
    return getattr(protocol, "__qualname__", repr(protocol))


class EngineError(Exception):
    """Base class of every error raised by ``arche.engine`` itself."""


class DuplicateExtensionError(EngineError):
    """A name is taken, or one extension object is being registered twice."""

    def __init__(self, name: str, *, registered_as: str | None = None) -> None:
        if registered_as is None:
            message = (
                f"an extension named {name!r} is already registered "
                "(give the second one a different name=...)"
            )
        else:
            message = (
                f"the object given as {name!r} is already registered as {registered_as!r}: it "
                "would be started twice (build a second instance)"
            )
        super().__init__(message)
        self.name = name


class MissingDependencyError(EngineError):
    """An extension requires a protocol that no registered extension provides."""

    def __init__(self, extension: str, protocol: type) -> None:
        super().__init__(
            f"{extension!r} requires {_label(protocol)}, but no registered extension provides it"
        )
        self.extension = extension
        self.protocol = protocol


class AmbiguousDependencyError(EngineError):
    """Several extensions provide a protocol and nothing says which one to use."""

    def __init__(self, extension: str | None, protocol: type, candidates: tuple[str, ...]) -> None:
        who = f"{extension!r} needs" if extension else "asked for"
        super().__init__(
            f"{who} {_label(protocol)}, provided by {', '.join(map(repr, candidates))}: "
            "choose one with bind={...} or by name"
        )
        self.extension = extension
        self.protocol = protocol
        self.candidates = candidates


class BindingError(EngineError):
    """``bind=`` names an extension that does not exist or does not provide the protocol."""


class DependencyCycleError(EngineError):
    """Required dependencies form a loop, so no start order exists.

    ``cycle`` is one loop, written as a closed walk (``("a", "b", "a")``). When the wiring
    holds several independent loops, ``cycles`` has one closed walk for each of them, so a
    single run shows every loop that has to be broken, not only the first one found.
    """

    def __init__(self, cycle: tuple[str, ...], *more: tuple[str, ...]) -> None:
        self.cycles: tuple[tuple[str, ...], ...] = (cycle, *more)
        if more:
            loops = "; ".join(" -> ".join(loop) for loop in self.cycles)
            super().__init__(f"required dependencies form {len(self.cycles)} cycles: {loops}")
        else:
            super().__init__("required dependencies form a cycle: " + " -> ".join(cycle))
        self.cycle = cycle


class UnknownServiceError(EngineError, LookupError):
    def __init__(self, protocol: type, name: str | None) -> None:
        suffix = f" named {name!r}" if name else ""
        super().__init__(f"no service{suffix} registered for {_label(protocol)}")
        self.protocol = protocol
        self.name = name


class EngineStateError(EngineError):
    """The operation is not allowed in the engine's current state."""


class LifecycleError(EngineError):
    """One or more extensions failed while wiring, starting or stopping."""

    def __init__(self, phase: str, errors: list[tuple[str, BaseException]]) -> None:
        detail = "; ".join(f"{name}: {error!r}" for name, error in errors)
        super().__init__(f"{phase} failed ({detail})")
        self.phase = phase
        self.errors = errors


class ContractViolationError(EngineError):
    """A service does not have the shape of the protocol it was registered under.

    ``violations`` lists, member by member, what is missing or does not fit (see
    ``arche.core.contracts``). Raised while wiring when the engine enforces contracts, so the
    mistake shows up at start-up with the names involved, not as an ``AttributeError`` deep
    inside a request.
    """

    def __init__(self, extension: str, protocol: type, violations: tuple[object, ...]) -> None:
        listing = "; ".join(str(v) for v in violations)
        super().__init__(
            f"{extension!r} provides {_label(protocol)}, but the service does not honour it: "
            f"{listing}"
        )
        self.extension = extension
        self.protocol = protocol
        self.violations = violations
