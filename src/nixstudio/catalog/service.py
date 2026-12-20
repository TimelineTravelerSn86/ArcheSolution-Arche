"""The catalog service: validates and indexes entries, searches them, and injects them.

Entries are checked once, when the service is built, so a mistake in curated content fails at
start-up and never reaches a user. Searching is a scan of a few dozen in-memory entries, so it
is full-Unicode and case-insensitive. Injecting goes through ``NotebooksProtocol``: this module
knows nothing about storage, and without the notebooks module everything but injecting works.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence

from arche.core import DeferredLogger, LogTarget
from nixstudio.catalog.errors import (
    CatalogUnavailableError,
    EntryNotFoundError,
    InvalidCatalogRequestError,
    InvalidEntryError,
)
from nixstudio.catalog.models import (
    CatalogStatus,
    Entry,
    EntryCell,
    EntrySummary,
    Injection,
    Level,
    Needs,
)
from nixstudio.catalog.properties import CatalogConfig
from nixstudio.catalog.protocols import CatalogSource
from nixstudio.catalog.scripts import scripts_for
from nixstudio.notebooks import CellDraft, NotebooksProtocol, Page, TagCount
from nixstudio.runner import Scripts

_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_NIXPKGS = "<nixpkgs"


def validate_entry(entry: Entry) -> None:
    """Raise ``InvalidEntryError`` unless ``entry`` follows the catalog's rules."""

    def refuse(why: str) -> InvalidEntryError:
        return InvalidEntryError(f"entry {entry.id!r}: {why}")

    if not _SLUG.fullmatch(entry.id):
        raise refuse("the id must be lowercase words joined by dashes")
    if not entry.title.strip() or not entry.summary.strip():
        raise refuse("a title and a summary are required")
    if not entry.cells:
        raise refuse("an entry needs at least one cell")
    if not entry.runnable_count:
        raise refuse("an entry needs at least one cell that can be run")
    if len(set(entry.tags)) != len(entry.tags) or not entry.tags:
        raise refuse("tags must be given and must not repeat")
    for tag in entry.tags:
        if not _SLUG.fullmatch(tag):
            raise refuse(f"the tag {tag!r} must be lowercase words joined by dashes")
    for position, cell in enumerate(entry.cells, start=1):
        if not cell.source.strip():
            raise refuse(f"cell {position} is empty")
        if cell.expected is not None and (not cell.kind.runnable or cell.mode.value != "eval"):
            raise refuse(f"cell {position} has an expected output but is not an evaluation")
    mentions_nixpkgs = any(_NIXPKGS in cell.source for cell in entry.cells)
    if entry.needs is Needs.PURE and mentions_nixpkgs:
        raise refuse("a pure entry must not import <nixpkgs>")
    if entry.needs is Needs.NIXPKGS and not mentions_nixpkgs:
        raise refuse("an entry that needs nixpkgs must import it")
    if entry.id in entry.related:
        raise refuse("an entry cannot be related to itself")


class CatalogService:
    """Implements ``CatalogProtocol``."""

    def __init__(
        self,
        config: CatalogConfig,
        sources: Sequence[CatalogSource],
        *,
        notebooks: NotebooksProtocol | None = None,
        logger: LogTarget | None = None,
    ) -> None:
        self._config = config
        self._sources = tuple(sources)
        self._notebooks = notebooks
        self._log = DeferredLogger()
        if logger is not None:
            self._log.attach(logger)
        self._entries = self._load(self._sources)
        self._scripts = scripts_for(self._entries.values())
        self._haystack = {entry.id: _haystack(entry) for entry in self._entries.values()}
        self._log.debug("catalog loaded", entries=len(self._entries), sources=len(self._sources))

    # -- wiring (the notebooks module may be connected after the service exists) -----------
    def attach_logger(self, logger: LogTarget) -> None:
        self._log.attach(logger)

    def use_notebooks(self, notebooks: NotebooksProtocol | None) -> None:
        self._notebooks = notebooks

    # -- loading ---------------------------------------------------------------------------
    @staticmethod
    def _load(sources: Sequence[CatalogSource]) -> dict[str, Entry]:
        found: dict[str, Entry] = {}
        for source in sources:
            for entry in source.entries():
                validate_entry(entry)
                if entry.id in found:
                    raise InvalidEntryError(
                        f"entry {entry.id!r} is defined twice (again by {source.name!r})"
                    )
                found[entry.id] = entry
        for entry in found.values():
            for other in entry.related:
                if other not in found:
                    raise InvalidEntryError(f"entry {entry.id!r} is related to unknown {other!r}")
        return found

    # -- browsing --------------------------------------------------------------------------
    def search(
        self,
        query: str = "",
        *,
        tag: str | None = None,
        level: str | None = None,
        needs: str | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> Page[EntrySummary]:
        wanted_level = _enum(Level, level, "level")
        wanted_needs = _enum(Needs, needs, "needs")
        size = self._page_size(limit)
        if offset < 0:
            raise InvalidCatalogRequestError("offset must not be negative")
        words = [word.casefold() for word in query.split()]
        wanted_tag = "-".join(tag.split()).casefold() if tag else None
        matches = [
            entry
            for entry in self._entries.values()
            if (wanted_level is None or entry.level is wanted_level)
            and (wanted_needs is None or entry.needs is wanted_needs)
            and (wanted_tag is None or wanted_tag in entry.tags)
            and all(word in self._haystack[entry.id] for word in words)
        ]
        matches.sort(key=lambda e: (e.level.rank, e.title.casefold(), e.id))
        page = matches[offset : offset + size]
        return Page(tuple(entry.overview() for entry in page), len(matches), size, offset)

    def get(self, entry_id: str) -> Entry:
        try:
            return self._entries[entry_id]
        except KeyError:
            raise EntryNotFoundError(f"no catalog entry {entry_id!r}") from None

    def tags(self) -> tuple[TagCount, ...]:
        counts = Counter(tag for entry in self._entries.values() for tag in entry.tags)
        ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
        return tuple(TagCount(tag, count) for tag, count in ordered)

    def _page_size(self, limit: int | None) -> int:
        config = self._config
        if limit is None:
            return min(config.default_page_size, config.max_page_size)
        if limit < 1:
            raise InvalidCatalogRequestError("limit must be at least 1")
        return min(limit, config.max_page_size)

    # -- injecting -------------------------------------------------------------------------
    async def inject(
        self,
        owner: str,
        entry_id: str,
        *,
        notebook_id: str | None = None,
        index: int | None = None,
        expected_revision: int | None = None,
        title: str | None = None,
    ) -> Injection:
        entry = self.get(entry_id)
        notebooks = self._notebooks
        if notebooks is None:
            raise CatalogUnavailableError("entries cannot be injected: no notebooks module")
        drafts = [self._draft(entry, part, cell) for part, cell in enumerate(entry.cells)]
        if notebook_id is None:
            if index is not None or expected_revision is not None:
                raise InvalidCatalogRequestError(
                    "index and revision only apply when adding to an existing notebook"
                )
            notebook = await notebooks.create(
                owner, title=title or entry.title, tags=self._tags_for(entry), cells=drafts
            )
            self._log.info("entry injected", entry=entry.id, notebook=notebook.id, created=True)
            return Injection(entry.id, True, notebook.id, notebook.revision, notebook.cells)
        if title is not None:
            raise InvalidCatalogRequestError("a title only applies to a new notebook")
        added = await notebooks.add_cells(
            owner, notebook_id, drafts, index=index, expected_revision=expected_revision
        )
        self._log.info("entry injected", entry=entry.id, notebook=notebook_id, created=False)
        return Injection(entry.id, False, notebook_id, added.revision, added.cells)

    def _draft(self, entry: Entry, part: int, cell: EntryCell) -> CellDraft:
        metadata = {"catalog": {"entry": entry.id, "part": part}} if self._config.provenance else {}
        return CellDraft(cell.kind, cell.source, cell.mode, cell.json_output, metadata)

    def _tags_for(self, entry: Entry) -> tuple[str, ...]:
        extra = self._config.new_notebook_tag.strip()
        return (*entry.tags, extra) if extra and extra not in entry.tags else entry.tags

    # -- the rest --------------------------------------------------------------------------
    def scripts(self) -> Scripts:
        return dict(self._scripts)

    def status(self) -> CatalogStatus:
        return CatalogStatus(
            entries=len(self._entries),
            tags=len(self.tags()),
            sources=tuple(source.name for source in self._sources),
            can_inject=self._notebooks is not None,
            simulated_answers=len(self._scripts),
        )


def _haystack(entry: Entry) -> str:
    parts = [entry.title, entry.summary, *entry.tags, *(cell.source for cell in entry.cells)]
    return "\n".join(parts).casefold()


def _enum[E: (Level, Needs)](kind: type[E], value: str | None, label: str) -> E | None:
    if value is None:
        return None
    try:
        return kind(value.strip().lower())
    except ValueError:
        allowed = ", ".join(str(member) for member in kind)
        raise InvalidCatalogRequestError(f"{label} must be one of: {allowed}") from None
