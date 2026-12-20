"""The reserved settings of the database extension (``DatabaseConfig(None)`` = defaults).

Everything here is read when the database opens; changing a value afterwards needs a restart
(an open connection cannot change its file).
"""

from __future__ import annotations

from arche.core import SettingRef, SettingsView
from arche.core.casts import non_negative_float, to_bool


def _path(value: object) -> str:
    text = str(value).strip()
    if not text:
        raise ValueError("must be a file path or :memory:")
    return text


class DatabaseConfig(SettingsView):
    path = SettingRef(
        "db_path",
        "state/arche.sqlite3",
        _path,
        'The sqlite file (its folder is created). ":memory:" gives a private database '
        "that disappears at shutdown.",
    )
    busy_timeout = SettingRef(
        "db_busy_timeout",
        5.0,
        non_negative_float,
        "Seconds to wait when another process holds the file locked.",
    )
    wal = SettingRef(
        "db_wal",
        True,
        to_bool,
        "Write-ahead logging for file databases: readers in other processes do not block.",
    )
    foreign_keys = SettingRef("db_foreign_keys", True, to_bool, "Enforce FOREIGN KEY constraints.")
    auto_migrate = SettingRef(
        "db_auto_migrate",
        True,
        to_bool,
        "Apply pending migrations at start-up. If false, start-up fails while any are pending.",
    )
