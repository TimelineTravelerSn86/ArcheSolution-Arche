"""The closure module's reserved settings (``ClosureConfig(None)`` gives the defaults).

All are read live: a change applies to the next request.
"""

from __future__ import annotations

from arche.core import SettingRef, SettingsView
from arche.core.casts import non_negative_int, positive_float, positive_int, to_bool


class ClosureConfig(SettingsView):
    max_paths = SettingRef(
        "closure_max_paths", 20_000, positive_int, "Most store paths one closure may have."
    )
    max_input_bytes = SettingRef(
        "closure_max_input_bytes",
        33_554_432,
        positive_int,
        "Largest pasted `nix path-info --json` text accepted (UTF-8 bytes).",
    )
    samples = SettingRef(
        "closure_samples", True, to_bool, "Allow the built-in `sample:<name>` closures."
    )
    cache_size = SettingRef(
        "closure_cache_size", 16, non_negative_int, "Analyses kept for reuse (0 keeps none)."
    )
    cache_ttl = SettingRef(
        "closure_cache_ttl", 3600.0, positive_float, "Seconds an analysis stays reusable."
    )
    layout_sweeps = SettingRef(
        "closure_layout_sweeps",
        4,
        non_negative_int,
        "Passes that reorder each layer to cut crossing edges (0 orders by weight only).",
    )
    mermaid_limit = SettingRef(
        "closure_mermaid_limit", 150, positive_int, "Most packages a Mermaid export may show."
    )
    weights_top = SettingRef(
        "closure_weights_top", 20, positive_int, "Heaviest items a weight breakdown lists."
    )
