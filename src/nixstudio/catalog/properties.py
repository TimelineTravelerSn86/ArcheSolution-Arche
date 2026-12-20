"""The catalog module's reserved settings (``CatalogConfig(None)`` gives the defaults).

All are read live: a change applies to the next request.
"""

from __future__ import annotations

from arche.core import SettingRef, SettingsView
from arche.core.casts import positive_int, to_bool


class CatalogConfig(SettingsView):
    default_page_size = SettingRef(
        "catalog_default_page_size", 20, positive_int, "Entries per page when none is asked."
    )
    max_page_size = SettingRef("catalog_max_page_size", 100, positive_int, "Most entries per call.")
    new_notebook_tag = SettingRef(
        "catalog_new_notebook_tag",
        "catalog",
        str,
        "Tag added to a notebook created from an entry (empty = none).",
    )
    provenance = SettingRef(
        "catalog_provenance",
        True,
        to_bool,
        "Record the entry in each injected cell's metadata (metadata.catalog.entry).",
    )
