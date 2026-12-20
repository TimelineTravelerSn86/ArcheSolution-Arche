"""Write a new module with the standard anatomy (principle P2, made hard to get wrong).

``arche new nixstudio.billing`` creates the package, with the files every module has, a
protocol, a reserved setting, a connector that reports health, and a test that wires it into
an Engine and checks the service against its protocol. What it writes passes
``arche lint`` and ``arche.audit`` as it stands, so the anatomy cannot drift by forgetting a
file.
"""

from __future__ import annotations

import re
from pathlib import Path

_FILES = {
    "__init__.py": '''"""{package}: {title}."""

from {package}._meta import NAME, VERSION
from {package}.api import {cls}Api
from {package}.errors import {cls}Error
from {package}.models import {cls}Status
from {package}.properties import {cls}Config
from {package}.protocols import {cls}Protocol
from {package}.service import {cls}Service

__version__ = VERSION

__all__ = [
    "NAME",
    "{cls}Api",
    "{cls}Config",
    "{cls}Error",
    "{cls}Protocol",
    "{cls}Service",
    "{cls}Status",
]
''',
    "_meta.py": 'NAME = "{package}"\nVERSION = "0.1.0"\n',
    "protocols.py": '''"""The contracts of {package}: what other modules may depend on."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from {package}.models import {cls}Status


@runtime_checkable
class {cls}Protocol(Protocol):
    def status(self) -> {cls}Status: ...
''',
    "properties.py": '''"""Settings reserved by {package}; defaults live beside the code."""

from __future__ import annotations

from arche.core import SettingRef, SettingsView
from arche.core.casts import to_bool


class {cls}Config(SettingsView):
    enabled = SettingRef("{key}_enabled", True, to_bool, "Turn {title} on.")
''',
    "models.py": '''"""Plain data of {package}."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class {cls}Status:
    enabled: bool
''',
    "errors.py": '''"""Failures of {package}: catch {cls}Error to catch them all."""

from __future__ import annotations


class {cls}Error(Exception):
    """Base class of every error raised by {package}."""
''',
    "service.py": '''"""What {package} does."""

from __future__ import annotations

from {package}.models import {cls}Status
from {package}.properties import {cls}Config


class {cls}Service:
    def __init__(self, config: {cls}Config) -> None:
        self._config = config

    def status(self) -> {cls}Status:
        return {cls}Status(enabled=self._config.enabled)
''',
    "api.py": '''"""The connector of {package}: what it provides, needs and reports."""

from __future__ import annotations

from collections.abc import Mapping
from arche.core import Connector, Health, ModuleSpec
from {package}._meta import NAME, VERSION
from {package}.properties import {cls}Config
from {package}.protocols import {cls}Protocol
from {package}.service import {cls}Service


class {cls}Api(Connector):
    spec = ModuleSpec(name=NAME, version=VERSION, provides=({cls}Protocol,))
    sections = (({cls}Config, None),)

    def __init__(self, settings: object | None = None) -> None:
        self._settings = settings
        self._service: {cls}Service | None = None

    def connect(self, dependencies: Mapping[type, object]) -> None:
        return None

    def provided(self) -> Mapping[type, object]:
        return {{{cls}Protocol: self.service()}}

    def service(self) -> {cls}Service:
        if self._service is None:
            self._service = {cls}Service({cls}Config(self._settings))
        return self._service

    def health(self) -> Health:
        return Health.ok(enabled=self.service().status().enabled)
''',
}

_TEST = """from arche.audit import audit_source
from arche.core import conformance
from arche.engine import Engine
from pathlib import Path

from {package} import {cls}Api, {cls}Protocol


def test_the_service_honours_its_protocol():
    engine = Engine(contracts="enforce").use({cls}Api())
    engine.wire()
    assert conformance({cls}Protocol, engine.get({cls}Protocol)) == ()


def test_the_module_reports_health():
    import asyncio

    async def run():
        async with Engine().use({cls}Api()) as engine:
            return await engine.health()

    assert asyncio.run(run()).ok


def test_the_module_follows_the_anatomy():
    import {package} as module

    assert audit_source(Path(module.__file__).parent).passes(strict=True)
"""


def _names(package: str) -> tuple[str, str, str]:
    leaf = package.rsplit(".", 1)[-1]
    if not re.fullmatch(r"[a-z][a-z0-9_]*", leaf):
        raise ValueError(f"the module name must be lower_snake_case, not {leaf!r}")
    cls = "".join(part.capitalize() for part in leaf.split("_"))
    return cls, leaf, leaf.replace("_", " ")


def scaffold(
    package: str, *, src: Path, tests: Path | None = None, force: bool = False
) -> list[Path]:
    """Create ``package`` (dotted) under ``src``; with ``tests`` also its test. Returns the
    files written. Refuses to overwrite unless ``force``."""
    if not all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", part) for part in package.split(".")):
        raise ValueError(f"not a dotted package name: {package!r}")
    cls, key, title = _names(package)
    target = src.joinpath(*package.split("."))
    fill = {"package": package, "cls": cls, "key": key, "title": title}
    plan = {target / name: text.format(**fill) for name, text in _FILES.items()}
    if tests is not None:
        folder = tests / f"test_{key}"
        plan[folder / f"test_{key}_api.py"] = _TEST.format(**fill)
    existing = [path for path in plan if path.exists()]
    if existing and not force:
        raise FileExistsError(f"{existing[0]} exists (use --force to overwrite)")
    # parent packages must be importable
    for parent in [target.parents[i] for i in range(len(package.split(".")) - 1)]:
        if parent != src and not (parent / "__init__.py").exists():
            plan[parent / "__init__.py"] = ""
    written: list[Path] = []
    for path, text in plan.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        written.append(path)
    return written
