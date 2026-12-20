import asyncio
from types import SimpleNamespace

import pytest

from arche.core import (
    Connector,
    Health,
    ModuleSpec,
    SettingRef,
    SettingsSwitch,
    SettingsView,
    Status,
    redact_url,
    worst,
)
from arche.logging import LogApi, LoggingConfig, LoggingSettings
from arche.pool import PoolApi, PoolConfig, PoolSettings
from arche.settings import SettingsApi, redact


# -- health -----------------------------------------------------------------------------
def test_status_severity_orders_ok_degraded_down():
    assert [s.severity for s in (Status.OK, Status.DEGRADED, Status.DOWN)] == [0, 1, 2]
    assert worst([Status.OK, Status.DOWN, Status.DEGRADED]) is Status.DOWN
    assert worst([Status.OK, Status.DEGRADED]) is Status.DEGRADED
    assert worst([]) is Status.OK


def test_health_factories_and_dict_form():
    assert Health() == Health.ok() and Health().status is Status.OK
    down = Health.down("no answer", url="redis://h", latency_ms=None)
    assert down.status is Status.DOWN and down.to_dict() == {
        "status": "down",
        "detail": "no answer",
        "data": {"url": "redis://h", "latency_ms": None},
    }
    assert Health.degraded("slow").status is Status.DEGRADED


# -- redaction --------------------------------------------------------------------------
@pytest.mark.parametrize(
    "text,expected",
    [
        ("redis://:s3cret@host:6379/0", "redis://:***@host:6379/0"),
        ("postgresql://app:hunter2@db.internal/main", "postgresql://app:***@db.internal/main"),
        ("amqps://u:p%40ss@mq:5671", "amqps://u:***@mq:5671"),
        ("redis://localhost:6379/0", "redis://localhost:6379/0"),
        ("http://host:8080/path@x", "http://host:8080/path@x"),
        ("redis://user@host", "redis://user@host"),
        (
            "failed: redis://:pw@a/0 then redis://:pw2@b/1",
            "failed: redis://:***@a/0 then redis://:***@b/1",
        ),
        ("no urls here", "no urls here"),
    ],
)
def test_redact_url_hides_only_the_password(text, expected):
    assert redact_url(text) == expected


def test_settings_redaction_covers_secret_keys_and_url_passwords():
    assert redact("db_password", "x") == "***" and redact("API_KEY", "x") == "***"
    assert redact("redis_url", "redis://:s3cret@h/0") == "redis://:***@h/0"
    assert redact("log_level", "debug") == "debug" and redact("log_max_files", 10) == 10


# -- settings switch --------------------------------------------------------------------
def test_a_switch_falls_back_to_defaults_until_it_is_pointed_at_real_settings():
    switch = SettingsSwitch()
    config = PoolConfig(switch)
    assert config.threads == 4 and switch.target is None
    source = SimpleNamespace(pool_threads=9)
    switch.point_to(source)
    assert config.threads == 9 and config.retries == 0  # partial source: the rest default
    source.pool_threads = 2
    assert config.threads == 2  # live
    switch.point_to(None)
    assert config.threads == 4


def test_a_switch_never_forwards_private_names():
    switch = SettingsSwitch(SimpleNamespace(_secret=1, public=2))
    assert switch.public == 2
    with pytest.raises(AttributeError):
        switch._secret
    with pytest.raises(AttributeError):
        SettingsSwitch().anything


# -- connector defaults and the modules' lifecycle hooks -----------------------------------
def test_connector_defaults_are_harmless_no_ops():
    class Mini(Connector):
        spec = ModuleSpec("mini", "1", (int,))

        def provided(self):
            return {int: 1}

        def connect(self, dependencies):
            pass

    mini = Mini()
    assert mini.offers() == (int,) and mini.sections == ()
    assert mini.start() is None and mini.stop() is None and mini.health() == Health.ok()


def test_each_module_declares_the_settings_it_reserves():
    assert LogApi.sections == ((LoggingConfig, LoggingSettings),)
    assert PoolApi.sections == ((PoolConfig, PoolSettings),)


def test_settings_offers_follow_the_sections_it_has_been_given():
    class View(SettingsView):
        x = SettingRef("t_x", 1, int, "x")

    api = SettingsApi(sections=[])
    assert api.offers() == api.spec.provides
    api.add_sections([(View, LoggingSettings)])
    assert api.offers() == (*api.spec.provides, LoggingSettings)


def test_logging_and_settings_stop_hooks_release_their_resources():
    async def main():
        log = LogApi()
        root = log.logger()
        await log.stop()
        settings = SettingsApi(sections=[], sources=[])
        service = settings.settings
        await settings.stop()
        return root, service, settings

    root, service, settings = asyncio.run(main())
    assert log_is_closed(root) and settings._settings is None


def log_is_closed(root):
    try:
        root.info("after close")  # must be a silent no-op, not an error
    except Exception:
        return False
    return True
