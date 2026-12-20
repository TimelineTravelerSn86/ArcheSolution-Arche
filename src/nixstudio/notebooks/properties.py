"""The notebooks module's reserved settings (``NotebooksConfig(None)`` gives the defaults).

All are read live: a change applies to the next request.
"""

from __future__ import annotations

from arche.core import SettingRef, SettingsView
from arche.core.casts import positive_int, to_bool


class NotebooksConfig(SettingsView):
    max_notebooks = SettingRef(
        "notebooks_max_notebooks", 1000, positive_int, "Notebooks one owner may have."
    )
    max_cells = SettingRef("notebooks_max_cells", 500, positive_int, "Cells one notebook may have.")
    max_cell_bytes = SettingRef(
        "notebooks_max_cell_bytes", 262_144, positive_int, "Largest single cell (UTF-8 bytes)."
    )
    max_notebook_bytes = SettingRef(
        "notebooks_max_notebook_bytes",
        5_242_880,
        positive_int,
        "Largest notebook, counting every cell's source (UTF-8 bytes).",
    )
    max_import_bytes = SettingRef(
        "notebooks_max_import_bytes", 5_242_880, positive_int, "Largest file accepted for import."
    )
    max_metadata_bytes = SettingRef(
        "notebooks_max_metadata_bytes",
        65_536,
        positive_int,
        "Largest metadata object on a notebook or a cell (as JSON).",
    )
    max_title_length = SettingRef(
        "notebooks_max_title_length", 200, positive_int, "Longest notebook title (characters)."
    )
    max_tags = SettingRef("notebooks_max_tags", 20, positive_int, "Tags on one notebook.")
    max_tag_length = SettingRef(
        "notebooks_max_tag_length", 40, positive_int, "Longest tag (characters)."
    )
    max_output_bytes = SettingRef(
        "notebooks_max_output_bytes",
        262_144,
        positive_int,
        "Output kept per stream when a run is saved with its cell (the rest is cut).",
    )
    default_page_size = SettingRef(
        "notebooks_default_page_size", 50, positive_int, "Notebooks per page when none is asked."
    )
    max_page_size = SettingRef(
        "notebooks_max_page_size", 200, positive_int, "Most notebooks (or search hits) per call."
    )
    store_outputs = SettingRef(
        "notebooks_store_outputs",
        True,
        to_bool,
        "Save each run's output and telemetry with its cell.",
    )
