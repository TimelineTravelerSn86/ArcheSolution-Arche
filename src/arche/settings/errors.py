"""Exceptions of the settings module."""

from __future__ import annotations


class SettingsError(Exception):
    """Base class of every error raised by ``arche.settings``."""


class UnknownSettingError(SettingsError, KeyError):
    """The key is not reserved by any registered section."""

    def __init__(self, key: str) -> None:
        super().__init__(key)
        self.key = key

    def __str__(self) -> str:
        return f"unknown setting: {self.key!r}"


class SettingValueError(SettingsError, ValueError):
    """A raw value could not be coerced to the setting's type."""

    def __init__(self, key: str, value: object, cause: BaseException | str) -> None:
        super().__init__(key, value, str(cause))
        self.key = key
        self.value = value
        self.reason = str(cause)

    def __str__(self) -> str:
        return f"invalid value {self.value!r} for setting {self.key!r}: {self.reason}"


class SettingsConflictError(SettingsError):
    """Two sections reserve the same key differently, or a section is bound twice."""


class SettingsSourceError(SettingsError):
    """A source (file, environment, database, ...) could not be read."""

    def __init__(self, source: str, message: str) -> None:
        super().__init__(f"{source}: {message}")
        self.source = source


class SettingsStoreError(SettingsError):
    """The requested operation needs a persistent store that is missing or too limited."""
