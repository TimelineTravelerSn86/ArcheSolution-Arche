"""The settings module's own bootstrap options, declared as descriptors.

These configure *how settings are loaded*, so they cannot come from the settings pipeline
itself. They are read from the process environment as ``ARCHE_SETTINGS_*`` (or passed in
code with ``SettingsOptions.of(...)``). Same mechanism as ``LoggingConfig``: nothing here
requires anything else to exist.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace

from arche.core import SettingRef, SettingsView


def _to_bool(value: object) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def _to_optional_path(value: object) -> Path | None:
    text = str(value).strip()
    return Path(text) if text else None


class _EnvAttributes:
    """``attrs.settings_db_path`` reads ``ARCHE_SETTINGS_DB_PATH`` from the environment."""

    def __init__(self, environ: Mapping[str, str], prefix: str) -> None:
        self._environ = environ
        self._prefix = prefix

    def __getattr__(self, name: str) -> str:
        if name.startswith("_"):
            raise AttributeError(name)
        try:
            return self._environ[(self._prefix + name).upper()]
        except KeyError:
            raise AttributeError(name) from None


class SettingsOptions(SettingsView):
    env_prefix = SettingRef(
        "settings_env_prefix", "ARCHE_", str, "Prefix of environment variables and .env keys."
    )
    env_file = SettingRef[Path | None](
        "settings_env_file", None, _to_optional_path, ".env file to read (none by default)."
    )
    config_file = SettingRef[Path | None](
        "settings_config_file", None, _to_optional_path, "TOML or JSON settings file."
    )
    db_path = SettingRef[Path | None](
        "settings_db_path", None, _to_optional_path, "sqlite file for persisted overrides."
    )
    strict = SettingRef(
        "settings_strict", False, _to_bool, "Fail on invalid values and unknown keys."
    )
    history_limit = SettingRef(
        "settings_history_limit", 1000, int, "Persisted changes kept in the history table."
    )

    @classmethod
    def from_environ(
        cls, environ: Mapping[str, str] | None = None, *, prefix: str = "ARCHE_"
    ) -> SettingsOptions:
        """Options read from ``<prefix>SETTINGS_*`` environment variables."""
        return cls(_EnvAttributes(os.environ if environ is None else environ, prefix))

    @classmethod
    def of(cls, **values: object) -> SettingsOptions:
        """Options given in code: ``SettingsOptions.of(db_path="x.sqlite3", strict=True)``."""
        keys = {ref.attr: ref.key for ref in cls.specs()}
        unknown = sorted(set(values) - set(keys))
        if unknown:
            raise TypeError(f"unknown option(s): {', '.join(unknown)}")
        return cls(SimpleNamespace(**{keys[name]: value for name, value in values.items()}))
