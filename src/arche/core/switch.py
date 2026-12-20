"""A stable stand-in for "the settings", pointed at the real ones whenever they arrive."""

from __future__ import annotations


class SettingsSwitch:
    """Hand this to a module that reads ``SettingRef`` descriptors and later ``point_to`` the
    settings object once it exists. Until then every lookup misses, so descriptors fall back to
    their defaults. Lets a module be built (and used) before, after, or without settings."""

    def __init__(self, target: object | None = None) -> None:
        self._target = target

    def point_to(self, target: object | None) -> None:
        self._target = target

    @property
    def target(self) -> object | None:
        return self._target

    def __getattr__(self, name: str) -> object:
        target = self.__dict__.get("_target")
        if target is None or name.startswith("_"):
            raise AttributeError(name)
        return getattr(target, name)
