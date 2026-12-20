"""nixstudio.catalog: curated, runnable examples of derivations, ready to put in a notebook.

Each entry is an explanation and a few cells that belong together. One call puts an entry into
a notebook (a new one, or an existing one at a chosen place) in a single step, and entries can
point into the closure and diff views. The examples also teach the simulated runner, so they
work with no Nix installed.
"""

from nixstudio.catalog._meta import NAME, VERSION
from nixstudio.catalog.api import CatalogApi
from nixstudio.catalog.builtin import ENTRIES, BuiltinSource
from nixstudio.catalog.errors import (
    CatalogError,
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
from nixstudio.catalog.protocols import CatalogProtocol, CatalogSettings, CatalogSource
from nixstudio.catalog.scripts import curated_scripts, scripts_for
from nixstudio.catalog.service import CatalogService, validate_entry

__version__ = VERSION


__all__ = [
    "ENTRIES",
    "NAME",
    "BuiltinSource",
    "CatalogApi",
    "CatalogConfig",
    "CatalogError",
    "CatalogProtocol",
    "CatalogService",
    "CatalogSettings",
    "CatalogSource",
    "CatalogStatus",
    "CatalogUnavailableError",
    "Entry",
    "EntryCell",
    "EntryNotFoundError",
    "EntrySummary",
    "Injection",
    "InvalidCatalogRequestError",
    "InvalidEntryError",
    "Level",
    "Needs",
    "curated_scripts",
    "scripts_for",
    "validate_entry",
]
