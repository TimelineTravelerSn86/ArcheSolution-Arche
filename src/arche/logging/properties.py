"""The module's reserved settings, declared as descriptors.

Nothing here requires a settings module to exist. ``LoggingConfig(None)`` yields the defaults;
``LoggingConfig(any_object)`` reads matching ``log_*`` attributes live and falls back to the
defaults for missing ones. ``LoggingConfig.specs()`` lists everything reserved.
"""

from __future__ import annotations

from pathlib import Path

from arche.core import SettingRef, SettingsView
from arche.logging.levels import Level


def _to_bool(value: object) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def _to_lower_str(value: object) -> str:
    return str(value).strip().lower()


class LoggingConfig(SettingsView):
    level = SettingRef("log_level", Level.INFO, Level.parse, "Minimum level emitted.")
    format = SettingRef(
        "log_format", "text", _to_lower_str, 'Console/file format: "text" or "json".'
    )
    console = SettingRef("log_console", True, _to_bool, "Write to the console.")
    color = SettingRef(
        "log_color", True, _to_bool, "Colorize console output when attached to a TTY."
    )
    to_file = SettingRef("log_to_file", False, _to_bool, "Write rotating log files.")
    directory = SettingRef("log_dir", Path("logs"), Path, "Directory for log files.")
    file_name = SettingRef("log_file_name", "app.log", str, "Base name of the log file.")
    max_bytes = SettingRef(
        "log_max_bytes", 10 * 1024 * 1024, int, "Rotate a file beyond this size."
    )
    max_files = SettingRef("log_max_files", 10, int, "Files kept, including the active one.")
    hashed_names = SettingRef(
        "log_hashed_names", False, _to_bool, "Prefix file names with a Nix-style hash."
    )
    to_sqlite = SettingRef("log_to_sqlite", False, _to_bool, "Also store records in sqlite.")
    sqlite_path = SettingRef(
        "log_sqlite_path", Path("logs/arche-logs.sqlite3"), Path, "sqlite database file."
    )
    sqlite_max_rows = SettingRef(
        "log_sqlite_max_rows", 100_000, int, "Rows kept in sqlite (0 = unlimited)."
    )
    use_queue = SettingRef(
        "log_use_queue", False, _to_bool, "Write files/sqlite from a background thread."
    )
    queue_size = SettingRef(
        "log_queue_size", 10_000, int, "Background queue capacity; overflow is dropped."
    )
    capture_caller = SettingRef(
        "log_capture_caller", False, _to_bool, "Record module/function/line of each call."
    )
