"""Every contract of the catalog module."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from nixstudio.catalog.models import CatalogStatus, Entry, EntrySummary, Injection
from nixstudio.notebooks import Page, TagCount
from nixstudio.runner import Scripts


@runtime_checkable
class CatalogSettings(Protocol):
    """The settings this module reserves (missing keys fall back to ``CatalogConfig``)."""

    @property
    def catalog_default_page_size(self) -> int: ...

    @property
    def catalog_max_page_size(self) -> int: ...

    @property
    def catalog_new_notebook_tag(self) -> str: ...

    @property
    def catalog_provenance(self) -> bool: ...


@runtime_checkable
class CatalogSource(Protocol):
    """Where entries come from. The built-in source is curated by hand; another could read a
    directory or a database. Entries are validated when the service loads them."""

    @property
    def name(self) -> str: ...

    def entries(self) -> Sequence[Entry]: ...


@runtime_checkable
class CatalogProtocol(Protocol):
    """Browsing curated entries and putting them into notebooks."""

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
        """Entries, easiest first. Every word of ``query`` must appear in the title, summary,
        tags or cell text (case-insensitive); the other arguments narrow the list further."""
        ...

    def get(self, entry_id: str) -> Entry: ...

    def tags(self) -> tuple[TagCount, ...]: ...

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
        """Put an entry's cells into a notebook in one step. Without ``notebook_id`` a new
        notebook is made (``title`` may name it); with one, the cells are inserted at
        ``index`` (default: the end), refused if ``expected_revision`` is stale."""
        ...

    def scripts(self) -> Scripts:
        """What the simulated runner can answer thanks to this catalog's examples."""
        ...

    def status(self) -> CatalogStatus: ...
