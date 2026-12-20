"""pydantic-settings adapter. Import this module only if you want pydantic.

Everything is derived from the same ``SettingSpec`` list the rest of the module uses, so the
generated model can never drift from what modules reserved. Each spec's ``cast`` becomes a
``BeforeValidator``: ``ARCHE_LOG_LEVEL=debug`` means exactly what it means everywhere else.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Annotated, Any

from pydantic import BeforeValidator, Field, ValidationError, create_model
from pydantic_settings import BaseSettings, SettingsConfigDict

from arche.settings.errors import SettingsSourceError, SettingValueError
from arche.settings.models import SettingSpec
from arche.settings.service import Settings


class ArcheBaseSettings(BaseSettings):
    """Base of generated models: unknown keys ignored, defaults validated, case-insensitive."""

    model_config = SettingsConfigDict(extra="ignore", validate_default=True, case_sensitive=False)


def _validator(spec: SettingSpec) -> Callable[[Any], Any]:
    """The spec's cast as a plain one-argument function that fails with ``ValueError``.

    Wrapping keeps pydantic's signature inspection trivial (classes such as ``Path`` have
    awkward signatures) and turns any cast failure into a normal validation error.
    """

    def validate(value: Any) -> Any:
        try:
            return spec.coerce(value)
        except SettingValueError as exc:
            raise ValueError(exc.reason) from exc

    return validate


def build_settings_model(
    specs: Iterable[SettingSpec],
    *,
    name: str = "ArcheSettings",
    base: type[BaseSettings] = ArcheBaseSettings,
) -> type[BaseSettings]:
    """A pydantic-settings class with one field per spec.

    The class is built at runtime, so type checkers do not see its fields. Use
    ``Settings.view(SomeConfig)`` where you want static typing.
    """
    fields: dict[str, Any] = {}
    for spec in specs:
        annotation: Any = spec.annotation
        if spec.cast is not None:
            annotation = Annotated[annotation, BeforeValidator(_validator(spec))]
        fields[spec.key] = (annotation, Field(default=spec.default, description=spec.doc or None))
    return create_model(name, __base__=base, **fields)


class PydanticSource:
    """A ``SettingsSource`` that lets pydantic-settings read the environment and a ``.env`` file.

    Only fields that were actually provided are returned (never defaults), so this layer sits
    in the order like any other. One invalid value makes pydantic reject the whole load; run
    with ``strict=True`` to see that as an error instead of a skipped source.
    """

    def __init__(
        self,
        model: type[BaseSettings],
        *,
        env_prefix: str = "ARCHE_",
        env_file: str | Path | None = None,
        name: str = "pydantic",
    ) -> None:
        self.name = name
        self._model = model
        self._env_prefix = env_prefix
        self._env_file = None if env_file is None else str(env_file)

    def load(self) -> Mapping[str, object]:
        try:
            instance = self._model(_env_prefix=self._env_prefix, _env_file=self._env_file)
        except ValidationError as exc:
            raise SettingsSourceError(self.name, str(exc)) from exc
        return {key: getattr(instance, key) for key in instance.model_fields_set}


def export_model(settings: Settings, *, name: str = "ArcheSettings") -> BaseSettings:
    """The current effective settings as a validated pydantic-settings instance."""
    model = build_settings_model(settings.specs(), name=name)
    return model(_env_file=None, **settings.snapshot())
