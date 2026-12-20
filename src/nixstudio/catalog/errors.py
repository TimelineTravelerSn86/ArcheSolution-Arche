"""Exceptions of the catalog module. The API layer maps each one to an HTTP status."""

from __future__ import annotations


class CatalogError(Exception):
    """Base class of every error raised by ``nixstudio.catalog`` itself."""


class EntryNotFoundError(CatalogError):
    """The catalog has no entry with that id."""


class InvalidCatalogRequestError(CatalogError):
    """The request is unacceptable: an unknown level or kind of entry, a bad page, or
    options that do not fit together (a title for an existing notebook, say)."""


class InvalidEntryError(CatalogError):
    """An entry's definition breaks the catalog's rules. Raised when a source is loaded, so a
    mistake in curated content fails at start-up and never reaches a user."""


class CatalogUnavailableError(CatalogError):
    """The work needs a module that is not connected (injecting needs the notebooks module)."""
