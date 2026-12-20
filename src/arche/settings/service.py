"""The Settings service: layered sources, typed resolution, overrides and change events.

Layers, lowest to highest priority: the defaults reserved by each section, then every source
in the order given (the persistent store is one of them, appended last unless you placed it),
then runtime overrides made with ``set``/``update``. The highest layer holding a valid value
wins; ``explain`` shows every layer's candidate.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Collection, Iterable, Mapping
from typing import Any

from arche.core import LogTarget, SettingsView
from arche.settings.accessor import make_accessor
from arche.settings.deferred import DeferredLogger
from arche.settings.errors import (
    SettingsConflictError,
    SettingsError,
    SettingsSourceError,
    SettingsStoreError,
    SettingValueError,
    UnknownSettingError,
)
from arche.settings.models import (
    LAYER_DEFAULT,
    LAYER_OVERRIDE,
    Candidate,
    Explanation,
    HistoryEntry,
    Section,
    SettingChange,
    SettingSpec,
    as_section,
    redact,
)
from arche.settings.protocols import (
    HistorySource,
    SettingsListener,
    SettingsSource,
    SnapshotCodec,
    WritableSource,
)
from arche.settings.serialization import JsonSnapshotCodec, fingerprint

_RESERVED_PREFIX = "settings_"  # bootstrap options (SettingsOptions) live in the same namespace


class _Layer:
    __slots__ = ("name", "source", "values")

    def __init__(self, name: str, source: SettingsSource | None, values: dict[str, Any]) -> None:
        self.name = name
        self.source = source
        self.values = values


class _Subscription:
    __slots__ = ("keys", "listener")

    def __init__(self, listener: SettingsListener, keys: frozenset[str] | None) -> None:
        self.listener = listener
        self.keys = keys


def _same(a: SettingSpec, b: SettingSpec) -> bool:
    return (a.default, a.annotation, a.cast) == (b.default, b.annotation, b.cast)


class Settings:
    """Implements ``SettingsProtocol``.

    ``Settings(sections, sources=[...], store=...)``. Raw values from sources are coerced with
    each setting's own ``cast`` (the same one its owning module uses), so a value means the
    same thing whichever layer it comes from. Invalid values are logged and skipped, falling
    through to the next layer, unless ``strict`` (then loading raises).
    """

    def __init__(
        self,
        sections: Iterable[Section | type[SettingsView]] = (),
        *,
        sources: Iterable[SettingsSource] = (),
        store: WritableSource | None = None,
        strict: bool = False,
        logger: LogTarget | None = None,
        codec: SnapshotCodec | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._lock = threading.RLock()
        self._strict = strict
        self._clock = clock
        self._codec: SnapshotCodec = codec or JsonSnapshotCodec()
        self._log = DeferredLogger()
        if logger is not None:
            self._log.attach(logger)

        self._specs: dict[str, SettingSpec] = {}
        self._sections: dict[type[SettingsView], Section] = {}
        self._accessors: dict[type[SettingsView], object] = {}
        self._subscriptions: list[_Subscription] = []

        self._sources: list[SettingsSource] = list(sources)
        self._store = store
        if store is not None and not any(s is store for s in self._sources):
            self._sources.append(store)

        self._override_layer = _Layer(LAYER_OVERRIDE, None, {})
        self._layers: list[_Layer] = [self._override_layer]
        self._resolved: dict[str, tuple[Any, str]] = {}
        self._reported: set[tuple[str, str]] = set()
        self._revision = ""

        self.register(*sections)
        self._reload(announce=False)

    # -- structure ------------------------------------------------------------------
    @property
    def strict(self) -> bool:
        return self._strict

    @property
    def revision(self) -> str:
        """Changes whenever any effective value changes (see ``serialization.fingerprint``)."""
        return self._revision

    @property
    def sections(self) -> tuple[Section, ...]:
        with self._lock:
            return tuple(self._sections.values())

    def specs(self) -> tuple[SettingSpec, ...]:
        with self._lock:
            return tuple(self._specs.values())

    def layers(self) -> tuple[str, ...]:
        """Layer names, lowest priority first (``default`` is implicit and always lowest)."""
        with self._lock:
            return (LAYER_DEFAULT, *(layer.name for layer in self._layers))

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and key.strip().lower() in self._specs

    def register(self, *sections: Section | type[SettingsView]) -> None:
        """Reserve the keys of one or more modules. Safe to repeat; conflicts raise."""
        with self._lock:
            incoming = [as_section(item) for item in sections]
            pending: dict[str, SettingSpec] = {}
            for section in incoming:
                for ref in section.view.specs():
                    spec = SettingSpec.from_ref(ref, section.name)
                    known = pending.get(spec.key) or self._specs.get(spec.key)
                    if known is None:
                        pending[spec.key] = spec
                    elif not _same(known, spec):
                        raise SettingsConflictError(
                            f"{spec.key!r} is reserved twice with different defaults or types "
                            f"({known.section} and {spec.section})"
                        )
            bindings: dict[type[SettingsView], Section] = {}
            for section in incoming:
                current = bindings.get(section.view) or self._sections.get(section.view)
                if current is None or (current.protocol is None and section.protocol is not None):
                    bindings[section.view] = section
                elif section.protocol not in (None, current.protocol):
                    raise SettingsConflictError(
                        f"{section.name} is already bound to {current.protocol!r}"
                    )
            if not pending and not bindings:
                return
            saved_specs, saved_sections = dict(self._specs), dict(self._sections)
            self._specs.update(pending)
            self._sections.update(bindings)
            try:
                self._rebuild("register")
            except SettingsError:
                self._specs, self._sections = saved_specs, saved_sections
                raise

    def view[V: SettingsView](self, section: type[V]) -> V:
        """Typed window onto a module's settings: ``settings.view(LoggingConfig).level``."""
        return section(self.accessor_for(section))

    def accessor_for(self, section: type[SettingsView]) -> object:
        """An object with the section's keys as live, read-only attributes (``log_level``, ...)."""
        with self._lock:
            found = self._accessors.get(section)
            if found is None:
                self.register(section)
                specs = [self._specs[ref.key] for ref in section.specs()]
                found = make_accessor(self, section.__name__, specs)
                self._accessors[section] = found
            return found

    # -- reading --------------------------------------------------------------------
    def get(self, key: str) -> Any:
        try:
            return self._resolved[key.strip().lower()][0]
        except KeyError:
            raise UnknownSettingError(key) from None

    def snapshot(self) -> dict[str, Any]:
        resolved = self._resolved
        return {key: value for key, (value, _layer) in resolved.items()}

    def export(self) -> bytes:
        """The current snapshot encoded by the configured ``SnapshotCodec``."""
        return self._codec.dumps(self.snapshot())

    def explain(self, key: str) -> Explanation:
        spec = self._spec(key)
        with self._lock:
            value, layer = self._resolved[spec.key]
            candidates: list[Candidate] = []
            for held in reversed(self._layers):
                raw = held.values.get(spec.key)
                if raw is None:
                    continue
                try:
                    spec.coerce(raw)
                    candidates.append(Candidate(held.name, raw))
                except SettingValueError as exc:
                    candidates.append(Candidate(held.name, raw, exc.reason))
        return Explanation(
            spec.key,
            value,
            layer,
            spec.default,
            spec.doc,
            spec.section,
            tuple(candidates),
        )

    # -- changing -------------------------------------------------------------------
    def set(self, key: str, value: object, *, persist: bool = False) -> None:
        """Override ``key`` now. With ``persist`` the store also remembers it for next time."""
        self.update({key: value}, persist=persist)

    def update(self, values: Mapping[str, object], *, persist: bool = False) -> None:
        """Override several keys at once: all values are validated before any is applied."""
        coerced: dict[str, Any] = {}
        for key, value in values.items():
            spec = self._spec(key)
            coerced[spec.key] = spec.coerce(value)
        with self._lock:
            if persist:
                store = self._require_store()
                for key, value in coerced.items():
                    store.save(key, value)
                layer = self._store_layer()
                if layer is not None:
                    layer.values.update(coerced)
            self._override_layer.values.update(coerced)
            changes = self._rebuild("set")
        self._announce(changes)

    def reset(self, key: str) -> None:
        """Drop the runtime override and any persisted value: back to what the sources say."""
        spec = self._spec(key)
        with self._lock:
            if self._store is not None:
                self._store.remove(spec.key)
                layer = self._store_layer()
                if layer is not None:
                    layer.values.pop(spec.key, None)
            self._override_layer.values.pop(spec.key, None)
            changes = self._rebuild("reset")
        self._announce(changes)

    def reload(self) -> None:
        """Read every source again and announce what changed."""
        self._reload(announce=True)

    def subscribe(
        self, listener: SettingsListener, keys: Collection[str] | None = None
    ) -> Callable[[], None]:
        """Call ``listener(change)`` whenever an effective value changes. Returns unsubscribe."""
        wanted = None if keys is None else frozenset(k.strip().lower() for k in keys)
        subscription = _Subscription(listener, wanted)
        with self._lock:
            self._subscriptions.append(subscription)

        def unsubscribe() -> None:
            with self._lock:
                if subscription in self._subscriptions:
                    self._subscriptions.remove(subscription)

        return unsubscribe

    # -- persistence ----------------------------------------------------------------
    def history(self, key: str | None = None, limit: int = 50) -> tuple[HistoryEntry, ...]:
        """Persisted changes, newest first. Needs a store that keeps history."""
        store = self._store
        if not isinstance(store, HistorySource):
            raise SettingsStoreError("the configured store does not keep a history")
        return store.history(None if key is None else self._spec(key).key, limit)

    def attach_logger(self, logger: LogTarget) -> None:
        """Start logging to ``logger``; anything held back so far is replayed first."""
        self._log.attach(logger)

    def close(self) -> None:
        close = getattr(self._store, "close", None)
        if callable(close):
            close()

    # -- internals ------------------------------------------------------------------
    def _spec(self, key: str) -> SettingSpec:
        try:
            return self._specs[key.strip().lower()]
        except KeyError:
            raise UnknownSettingError(key) from None

    def _require_store(self) -> WritableSource:
        if self._store is None:
            raise SettingsStoreError("no persistent store is configured (pass store=...)")
        return self._store

    def _store_layer(self) -> _Layer | None:
        if self._store is None:
            return None
        return next((layer for layer in self._layers if layer.source is self._store), None)

    def _reload(self, *, announce: bool) -> None:
        with self._lock:
            previous = {id(held.source): held for held in self._layers if held.source is not None}
            loaded = [
                _Layer(source.name, source, self._load(source, previous.get(id(source))))
                for source in self._sources
            ]
            unknown = self._unknown_keys(loaded)
            if unknown and self._strict:
                where = "; ".join(f"{name}: {', '.join(keys)}" for name, keys in unknown)
                raise SettingsError(f"unknown setting keys ({where})")
            saved_layers, saved_reported = self._layers, set(self._reported)
            self._layers = [*loaded, self._override_layer]
            self._reported.clear()
            try:
                changes = self._rebuild("reload")
            except SettingsError:
                self._layers, self._reported = saved_layers, saved_reported
                raise
            for name, keys in unknown:
                self._log.warning("unknown settings ignored", source=name, keys=list(keys))
            self._log.debug(
                "settings loaded",
                layers=[layer.name for layer in loaded],
                overridden=sorted(
                    k for k, (_v, layer) in self._resolved.items() if layer != LAYER_DEFAULT
                ),
            )
        if announce:
            self._announce(changes)

    def _load(self, source: SettingsSource, previous: _Layer | None) -> dict[str, Any]:
        try:
            raw = source.load()
        except Exception as exc:
            error = (
                exc
                if isinstance(exc, SettingsSourceError)
                else SettingsSourceError(source.name, repr(exc))
            )
            if self._strict:
                raise error from exc
            self._log.error("settings source failed", source=source.name, error=str(error))
            return dict(previous.values) if previous is not None else {}
        return {str(key).strip().lower(): value for key, value in raw.items()}

    def _unknown_keys(self, layers: Iterable[_Layer]) -> list[tuple[str, tuple[str, ...]]]:
        found: list[tuple[str, tuple[str, ...]]] = []
        for layer in layers:
            keys = tuple(
                sorted(
                    k
                    for k in layer.values
                    if k not in self._specs and not k.startswith(_RESERVED_PREFIX)
                )
            )
            if keys:
                found.append((layer.name, keys))
        return found

    def _resolve(
        self, spec: SettingSpec, issues: list[tuple[str, str, SettingValueError]]
    ) -> tuple[Any, str]:
        for layer in reversed(self._layers):
            raw = layer.values.get(spec.key)
            if raw is None:
                continue
            try:
                return spec.coerce(raw), layer.name
            except SettingValueError as exc:
                issues.append((layer.name, spec.key, exc))
        return spec.default, LAYER_DEFAULT

    def _rebuild(self, reason: str) -> list[SettingChange]:
        """Re-resolve every key, commit, and return what changed. Caller holds the lock."""
        resolved: dict[str, tuple[Any, str]] = {}
        issues: list[tuple[str, str, SettingValueError]] = []
        for key, spec in self._specs.items():
            resolved[key] = self._resolve(spec, issues)
        if issues and self._strict:
            raise SettingsError("; ".join(f"[{layer}] {error}" for layer, _key, error in issues))
        for layer_name, key, error in issues:
            if (layer_name, key) not in self._reported:
                self._reported.add((layer_name, key))
                self._log.error(
                    "invalid setting value ignored",
                    key=key,
                    layer=layer_name,
                    value=redact(key, error.value),
                    reason=error.reason,
                )
        previous, self._resolved = self._resolved, resolved
        self._revision = fingerprint({key: value for key, (value, _layer) in resolved.items()})
        now = self._clock()
        return [
            SettingChange(key, previous[key][0], value, layer, reason, now)
            for key, (value, layer) in resolved.items()
            if key in previous and previous[key][0] != value
        ]

    def _announce(self, changes: Iterable[SettingChange]) -> None:
        for change in changes:
            self._log.info(
                "setting changed",
                key=change.key,
                old=redact(change.key, change.old),
                new=redact(change.key, change.new),
                layer=change.layer,
                reason=change.reason,
            )
            with self._lock:
                targets = [
                    s.listener
                    for s in self._subscriptions
                    if s.keys is None or change.key in s.keys
                ]
            for listener in targets:
                try:
                    listener(change)
                except Exception as exc:  # a listener must never break the one changing settings
                    self._log.error(
                        "settings listener failed",
                        key=change.key,
                        error=repr(exc),
                        exc_info=exc,
                    )

    def __repr__(self) -> str:
        layers = list(self.layers())
        return f"<Settings keys={len(self._specs)} layers={layers} rev={self._revision}>"
