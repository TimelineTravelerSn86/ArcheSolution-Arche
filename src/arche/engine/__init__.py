"""arche.engine: the composition root. Register extensions once; it wires and runs them.

This file is only the module's public surface. ``arche.engine.presets`` (ready-made
compositions) is not imported here, so the engine never depends on concrete extensions.
"""

from arche.engine._meta import NAME, VERSION
from arche.engine.errors import (
    AmbiguousDependencyError,
    BindingError,
    ContractViolationError,
    DependencyCycleError,
    DuplicateExtensionError,
    EngineError,
    EngineStateError,
    LifecycleError,
    MissingDependencyError,
    UnknownServiceError,
)
from arche.engine.models import (
    ContractIssue,
    Edge,
    EngineState,
    EventKind,
    ExtensionInfo,
    ExtensionState,
    HealthReport,
    Impact,
    LifecycleEvent,
    Node,
    Plan,
    StartupProfile,
)
from arche.engine.protocols import (
    EngineProtocol,
    ExtensionProtocol,
    LifecycleListener,
    SectionSink,
)
from arche.engine.registry import Registry
from arche.engine.resolver import resolve
from arche.engine.service import Engine

__version__ = VERSION

__all__ = [
    "NAME",
    "AmbiguousDependencyError",
    "BindingError",
    "ContractIssue",
    "ContractViolationError",
    "DependencyCycleError",
    "DuplicateExtensionError",
    "Edge",
    "Engine",
    "EngineError",
    "EngineProtocol",
    "EngineState",
    "EngineStateError",
    "EventKind",
    "ExtensionInfo",
    "ExtensionProtocol",
    "ExtensionState",
    "HealthReport",
    "Impact",
    "LifecycleError",
    "LifecycleEvent",
    "LifecycleListener",
    "MissingDependencyError",
    "Node",
    "Plan",
    "Registry",
    "SectionSink",
    "StartupProfile",
    "UnknownServiceError",
    "resolve",
]
