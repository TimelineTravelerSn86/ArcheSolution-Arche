"""Environment variables: ``ARCHE_LOG_LEVEL=debug`` sets ``log_level``."""

from __future__ import annotations

import os
from collections.abc import Mapping

from arche.settings.sources.base import strip_prefix


class EnvSource:
    """Every variable starting with ``prefix`` becomes a raw value. Read live on each load."""

    def __init__(
        self,
        prefix: str = "ARCHE_",
        *,
        environ: Mapping[str, str] | None = None,
        name: str = "env",
    ) -> None:
        if not prefix:
            raise ValueError("an environment prefix must not be empty")
        self.name = name
        self._prefix = prefix
        self._environ = environ

    def load(self) -> Mapping[str, object]:
        environ = os.environ if self._environ is None else self._environ
        return dict(strip_prefix(environ.items(), self._prefix))
