"""The module's port: one object that provides settings and receives what settings needs."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import cast

from arche.core import Connector, Handle, Health, ModuleSpec, SettingsView, contract_of
from arche.logging.protocols import LoggerProtocol
from arche.settings._meta import NAME, VERSION
from arche.settings.models import Section, as_section
from arche.settings.properties import SettingsOptions
from arche.settings.protocols import SettingsProtocol, SettingsSource, WritableSource
from arche.settings.sections import standard_sections
from arche.settings.service import Settings
from arche.settings.sources import DotenvSource, EnvSource, FileSource, SqliteSettingsStore


class SettingsApi(Connector):
    """Connection point of ``arche.settings``.

    Providing side: ``provided()`` offers ``SettingsProtocol`` plus, for every section bound to
    a protocol, an object satisfying it (``LoggingSettings`` for logging). Receiving side:
    ``connect()`` accepts a ``LoggerProtocol`` (optional: messages are held until one arrives).

    Boot order that avoids the logging <-> settings cycle, with no rebuilds::

        settings, logging = SettingsApi(), LogApi()
        logging.connect(settings.provided())   # logging reads its configuration from settings
        settings.connect(logging.provided())   # settings now logs through logging
    """

    spec = ModuleSpec(
        name=NAME,
        version=VERSION,
        provides=(SettingsProtocol,),
        optional=(LoggerProtocol,),
    )

    def __init__(
        self,
        sections: Iterable[Section | type[SettingsView]] | None = None,
        *,
        options: SettingsOptions | None = None,
        sources: Iterable[SettingsSource] | None = None,
        store: WritableSource | None = None,
    ) -> None:
        self._sections = tuple(
            as_section(item) for item in (standard_sections() if sections is None else sections)
        )
        self._options = options
        self._sources = None if sources is None else tuple(sources)
        self._store = store
        self._logger: LoggerProtocol | None = None
        self._settings: Settings | None = None

    @property
    def settings(self) -> Settings:
        """The service, built on first use from the options, sources and store given."""
        if self._settings is None:
            self._settings = self._build()
        return self._settings

    def _build(self) -> Settings:
        options = self._options or SettingsOptions.from_environ()
        sources = self._sources
        if sources is None:
            built: list[SettingsSource] = []
            if options.config_file is not None:
                built.append(FileSource(options.config_file))
            if options.env_file is not None:
                built.append(DotenvSource(options.env_file, options.env_prefix))
            built.append(EnvSource(options.env_prefix))
            sources = tuple(built)
        store = self._store
        if store is None and options.db_path is not None:
            store = SqliteSettingsStore(options.db_path, history_limit=options.history_limit)
        service = Settings(self._sections, sources=sources, store=store, strict=options.strict)
        if self._logger is not None:
            service.attach_logger(self._logger.child("settings"))
        return service

    def connect(self, dependencies: Mapping[type, object]) -> None:
        logger = dependencies.get(LoggerProtocol)
        if logger is None:
            return
        self._logger = cast(LoggerProtocol, logger)
        if self._settings is not None:
            self._settings.attach_logger(self._logger.child("settings"))

    def add_sections(self, sections: Iterable[tuple[type[SettingsView], type | None]]) -> None:
        """Reserve more modules' settings (called by an engine with every extension's
        ``sections``). Safe to repeat, and safe before or after the service is built, but
        reserve first where you can: keys a source already held are reported as unknown if
        the service was built (and loaded) before their section arrived. With an engine this
        just means asking it for settings (``engine.get(SettingsProtocol)``) instead of
        reaching for ``SettingsApi.settings`` before ``wire()``."""
        known = {section.view for section in self._sections}
        pending: list[Section] = []
        for view, protocol in sections:
            if view not in known:  # also drops repeats inside this very batch
                known.add(view)
                pending.append(Section(view, protocol))
        added = tuple(pending)
        if not added:
            return
        self._sections = (*self._sections, *added)
        if self._settings is not None:
            self._settings.register(*added)

    def offers(self) -> tuple[type, ...]:
        return (*self.spec.provides, *(s.protocol for s in self._sections if s.protocol))

    async def stop(self) -> None:
        self.close()

    def health(self) -> Health:
        """Always ``ok`` while the service exists; the data says which configuration is live:
        its ``revision`` (it changes whenever any effective value does), the ``layers`` it
        resolves from and how many settings are reserved."""
        service = self._settings
        if service is None:
            return Health.ok(built=False)
        return Health.ok(
            revision=service.revision,
            layers=list(service.layers()),
            settings=len(service.specs()),
        )

    def provided(self) -> Mapping[type, object]:
        service = self.settings
        offered: dict[type, object] = {SettingsProtocol: service}
        for section in self._sections:
            if section.protocol is not None:
                offered[section.protocol] = service.accessor_for(section.view)
        return offered

    def handles(self) -> tuple[Handle, ...]:
        """The settings service plus one handle per section protocol this module serves."""
        extra = tuple(
            Handle(NAME, VERSION, s.protocol.__qualname__, contract_of(s.protocol))
            for s in self._sections
            if s.protocol is not None
        )
        return (*self.spec.handles(), *extra)

    def close(self) -> None:
        if self._settings is not None:
            self._settings.close()
            self._settings = None
