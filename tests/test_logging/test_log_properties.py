from pathlib import Path
from types import SimpleNamespace

import pytest

from arche.core import protocol_members
from arche.logging import Level, LoggingConfig, LoggingSettings


def test_defaults_without_any_settings_source():
    cfg = LoggingConfig()
    assert cfg.level is Level.INFO
    assert cfg.max_files == 10
    assert cfg.directory == Path("logs")
    assert cfg.to_file is False


def test_partial_source_is_coerced_and_missing_keys_default():
    cfg = LoggingConfig(
        SimpleNamespace(log_level="debug", log_max_files="3", log_to_file="true", log_dir="/tmp/x")
    )
    assert cfg.level is Level.DEBUG
    assert cfg.max_files == 3
    assert cfg.to_file is True
    assert cfg.directory == Path("/tmp/x")
    assert cfg.max_bytes == 10 * 1024 * 1024  # not provided -> default


def test_reads_are_live():
    source = SimpleNamespace(log_max_files=5)
    cfg = LoggingConfig(source)
    source.log_max_files = 7
    assert cfg.max_files == 7


def test_none_value_falls_back_to_default():
    assert LoggingConfig(SimpleNamespace(log_max_files=None)).max_files == 10


def test_view_is_read_only():
    with pytest.raises(AttributeError):
        LoggingConfig().max_files = 1  # type: ignore[misc]


def test_specs_are_the_reserved_settings_and_match_the_protocol():
    specs = LoggingConfig.specs()
    assert {s.key for s in specs} == protocol_members(LoggingSettings)
    max_files = next(s for s in specs if s.key == "log_max_files")
    assert (max_files.default, max_files.annotation) == (10, int)
