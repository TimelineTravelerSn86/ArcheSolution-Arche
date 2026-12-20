"""Read the form of a wired engine. Nothing is started and no setting is read."""

from __future__ import annotations

import enum
import inspect
import math
from collections.abc import Mapping
from pathlib import PurePath

from arche.core import SettingsView, is_protocol, member_types, surface_of
from arche.engine import Engine
from arche.form.model import (
    Connection,
    ExtensionForm,
    Form,
    MemberForm,
    ParameterForm,
    ParameterKind,
    SettingForm,
)

_KINDS = {
    inspect.Parameter.POSITIONAL_ONLY: ParameterKind.POSITIONAL,
    inspect.Parameter.POSITIONAL_OR_KEYWORD: ParameterKind.EITHER,
    inspect.Parameter.VAR_POSITIONAL: ParameterKind.ARGS,
    inspect.Parameter.KEYWORD_ONLY: ParameterKind.KEYWORD,
    inspect.Parameter.VAR_KEYWORD: ParameterKind.KWARGS,
}


def contract_name(protocol: type) -> str:
    return f"{protocol.__module__}:{protocol.__qualname__}"


def contract_form(protocol: type) -> dict[str, MemberForm]:
    """The shape and declared types of a protocol (empty for a class that is not one)."""
    if not is_protocol(protocol):
        return {}
    members: dict[str, MemberForm] = {}
    for member in surface_of(protocol).members:
        types = member_types(protocol, member.name)
        parameters = tuple(
            ParameterForm(
                p.name,
                _KINDS[p.kind],
                p.default is not inspect.Parameter.empty,
                types.get(p.name, ""),
            )
            for p in member.parameters
        )
        members[member.name] = MemberForm(str(member.kind), parameters, types.get("return", ""))
    return members


def _plain(value: object) -> object:
    """A default as JSON data that reads the same on every machine."""
    if isinstance(value, enum.Enum):
        return _plain(value.value)
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else repr(value)
    if isinstance(value, PurePath):
        return value.as_posix()
    if isinstance(value, Mapping):
        return {str(k): _plain(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, (set, frozenset)):
        return sorted((_plain(v) for v in value), key=repr)
    return f"<{getattr(value, '__qualname__', type(value).__qualname__)}>"


def snapshot(engine: Engine) -> Form:
    """Wire ``engine`` (idempotent) and describe what it is."""
    plan = engine.wire()
    offered: dict[str, list[type]] = {name: [] for name in engine.names}
    for protocol in engine.registry.protocols():
        for owner in engine.registry.providers(protocol):
            offered[owner].append(protocol)

    seen: dict[str, type] = {}

    def names(protocols: tuple[type, ...] | list[type]) -> tuple[str, ...]:
        for protocol in protocols:
            if seen.setdefault(contract_name(protocol), protocol) is not protocol:
                raise ValueError(f"two different contracts are called {contract_name(protocol)}")
        return tuple(sorted({contract_name(p) for p in protocols}))

    extensions: dict[str, ExtensionForm] = {}
    settings: dict[str, SettingForm] = {}
    for name in sorted(engine.names):
        extension = engine.extension(name)
        spec = extension.spec
        provides = names(spec.provides)
        extensions[name] = ExtensionForm(
            spec.name,
            spec.version,
            provides,
            names(spec.requires),
            names(spec.optional),
            names(getattr(spec, "deferred", ())),
            tuple(sorted(set(names(offered[name])) - set(provides))),
        )
        for view, _protocol in getattr(extension, "sections", ()):
            if isinstance(view, type) and issubclass(view, SettingsView):
                for ref in view.specs():
                    settings.setdefault(ref.key, SettingForm(name, _plain(ref.default)))

    connections = tuple(
        sorted(
            {
                Connection(
                    e.consumer, contract_name(e.protocol), e.provider, e.required, e.deferred
                )
                for e in plan.edges
            }
        )
    )
    contracts = {name: contract_form(protocol) for name, protocol in sorted(seen.items())}
    return Form(extensions, contracts, connections, settings)
