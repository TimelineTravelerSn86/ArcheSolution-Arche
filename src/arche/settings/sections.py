"""The sections arche ships with: which module's settings are served under which protocol.

This is the one place where ``arche.settings`` names another module's settings. Adding a
module means adding a line here (or passing your own ``sections=`` to ``SettingsApi``).
"""

from __future__ import annotations

from arche.logging.properties import LoggingConfig
from arche.logging.protocols import LoggingSettings
from arche.pool.properties import PoolConfig
from arche.pool.protocols import PoolSettings
from arche.settings.models import Section


def standard_sections() -> tuple[Section, ...]:
    return (
        Section(LoggingConfig, LoggingSettings),
        Section(PoolConfig, PoolSettings),
    )
