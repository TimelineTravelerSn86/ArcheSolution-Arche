"""Settings reserved by arche.limits; defaults live beside the code."""

from __future__ import annotations

from arche.core import SettingRef, SettingsView
from arche.core.casts import one_of, positive_int, to_bool
from arche.limits.models import parse_overrides


def _overrides(value: object) -> str:
    text = str(value).strip()
    parse_overrides(text)  # a setting that could not be applied is refused when it is read
    return text


class LimitsConfig(SettingsView):
    enabled = SettingRef(
        "limits_enabled", True, to_bool, "Turn rate limits on. Off, every request is admitted."
    )
    store = SettingRef(
        "limits_store",
        "memory",
        one_of("memory", "database"),
        '"memory" keeps allowances in this process, which is right for one process. "database" '
        "keeps them in the shared database, so that several server processes on one machine "
        "draw on the same allowances (each decision is a small write).",
    )
    max_keys = SettingRef(
        "limits_max_keys",
        10_000,
        positive_int,
        "The most (rule, key) allowances remembered at once; idle ones are forgotten first.",
    )
    overrides = SettingRef(
        "limits_overrides",
        "",
        _overrides,
        "Change a rule without code: name=burst/seconds, comma separated (run=20/60).",
    )
