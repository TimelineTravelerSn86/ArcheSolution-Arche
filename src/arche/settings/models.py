"""Plain data the settings module passes around."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePath
from typing import Any

from arche.core import SettingRef, SettingsView, redact_url
from arche.settings.errors import SettingValueError

LAYER_DEFAULT = "default"
LAYER_OVERRIDE = "override"

_SENSITIVE = ("password", "secret", "token", "credential", "api_key", "apikey")


def redact(key: str, value: object) -> object:
    """Hide secrets in logs and explanations: whole values of keys that look like secrets,
    and the password inside any URL (``redis://:pw@host`` -> ``redis://:***@host``)."""
    lowered = key.lower()
    if any(part in lowered for part in _SENSITIVE):
        return "***"
    return redact_url(value) if isinstance(value, str) else value


def annotation_of(default: object) -> type:
    """The type a settings class should declare for ``default`` (concrete paths -> Path)."""
    return Path if isinstance(default, PurePath) else type(default)


@dataclass(frozen=True, slots=True)
class SettingSpec:
    """One reserved setting, flattened from a module's ``SettingRef`` descriptor."""

    key: str
    default: Any
    annotation: type
    cast: Callable[[Any], Any] | None = None
    doc: str = ""
    section: str = ""

    @classmethod
    def from_ref(cls, ref: SettingRef[Any], section: str = "") -> SettingSpec:
        return cls(ref.key, ref.default, annotation_of(ref.default), ref.cast, ref.doc, section)

    def coerce(self, raw: object) -> Any:
        """Typed value for ``raw``; raises ``SettingValueError`` when it does not fit."""
        if raw is None:
            raise SettingValueError(self.key, raw, "None is not a value (use reset() instead)")
        if self.cast is None:
            return raw
        try:
            return self.cast(raw)
        except Exception as exc:
            raise SettingValueError(self.key, raw, exc) from exc


@dataclass(frozen=True, slots=True)
class Section:
    """One module's settings: its descriptor view and, optionally, the protocol it exposes."""

    view: type[SettingsView]
    protocol: type | None = None

    @property
    def name(self) -> str:
        return self.view.__name__


def as_section(item: Section | type[SettingsView]) -> Section:
    return item if isinstance(item, Section) else Section(item)


@dataclass(frozen=True, slots=True)
class SettingChange:
    """The effective value of ``key`` changed. ``layer`` is the layer now supplying it."""

    key: str
    old: object
    new: object
    layer: str
    reason: str  # "set", "reset", "reload"
    timestamp: float


@dataclass(frozen=True, slots=True)
class Candidate:
    """What one layer holds for a key."""

    layer: str
    raw: object
    error: str | None = None

    @property
    def valid(self) -> bool:
        return self.error is None


@dataclass(frozen=True, slots=True)
class Explanation:
    """Why a setting has the value it has. ``candidates`` run from highest to lowest layer."""

    key: str
    value: object
    layer: str
    default: object
    doc: str
    section: str
    candidates: tuple[Candidate, ...]

    def render(self) -> str:
        lines = [
            f"{self.key} = {redact(self.key, self.value)!r}",
            f"  from: {self.layer}",
            f"  default: {redact(self.key, self.default)!r}",
        ]
        if self.doc:
            lines.append(f"  doc: {self.doc}")
        for candidate in self.candidates:
            note = f"  (ignored: {candidate.error})" if candidate.error else ""
            lines.append(f"  - {candidate.layer}: {redact(self.key, candidate.raw)!r}{note}")
        return "\n".join(lines)


@dataclass(frozen=True, slots=True)
class HistoryEntry:
    """One persisted change. ``action`` is ``"set"`` or ``"remove"``."""

    id: int
    key: str
    action: str
    value: object
    previous: object
    timestamp: float
