from pathlib import Path

from arche.core import Handle
from arche.logging import (
    Level,
    LogApi,
    LoggerProtocol,
    LoggingConfig,
    LoggingSettings,
    MemorySink,
)
from arche.pool import PoolConfig, PoolSettings
from arche.settings import (
    EnvSource,
    MemorySource,
    Section,
    SettingsApi,
    SettingsOptions,
    SettingsProtocol,
    SqliteSettingsStore,
    standard_sections,
)


class FakeLog:
    def __init__(self, name="root", shared=None):
        self.name = name
        self.records = shared if shared is not None else []

    def child(self, suffix):
        return FakeLog(f"{self.name}.{suffix}", self.records)

    def _add(self, level, message, fields):
        self.records.append((self.name, level, message, fields))

    def debug(self, message, *args, exc_info=None, **fields):
        self._add("debug", message, fields)

    def info(self, message, *args, exc_info=None, **fields):
        self._add("info", message, fields)

    def warning(self, message, *args, exc_info=None, **fields):
        self._add("warning", message, fields)

    def error(self, message, *args, exc_info=None, **fields):
        self._add("error", message, fields)


def test_spec_declares_what_is_provided_and_optional():
    spec = SettingsApi.spec
    assert spec.provides == (SettingsProtocol,)
    assert spec.requires == () and spec.optional == (LoggerProtocol,)


def test_standard_sections_serve_logging_and_pool_settings():
    assert standard_sections() == (
        Section(LoggingConfig, LoggingSettings),
        Section(PoolConfig, PoolSettings),
    )


def test_provided_offers_the_service_and_one_object_per_bound_protocol():
    api = SettingsApi(sources=[MemorySource({"log_level": "debug"})])
    offered = api.provided()
    assert set(offered) == {SettingsProtocol, LoggingSettings, PoolSettings}
    assert isinstance(offered[SettingsProtocol], SettingsProtocol)
    assert isinstance(offered[LoggingSettings], LoggingSettings)
    assert isinstance(offered[PoolSettings], PoolSettings)
    assert offered[LoggingSettings].log_level is Level.DEBUG
    assert api.provided()[SettingsProtocol] is api.settings  # one service, built once


def test_handles_include_the_dynamic_section_protocols_and_check_compatibility():
    handles = SettingsApi().handles()
    by_protocol = {h.protocol: h for h in handles}
    assert set(by_protocol) == {"SettingsProtocol", "LoggingSettings", "PoolSettings"}
    assert all(h.module == "arche.settings" for h in handles)
    again = Handle.from_token(by_protocol["LoggingSettings"].to_token())
    assert again.accepts(LoggingSettings) and not again.accepts(SettingsProtocol)


def test_custom_sections_replace_the_standard_ones():
    api = SettingsApi(sections=[LoggingConfig], sources=[])
    assert set(api.provided()) == {SettingsProtocol}  # bound to no protocol -> not offered
    assert len(api.handles()) == 1
    assert "log_level" in api.settings


def test_connect_hands_settings_a_logger_and_replays_what_it_held_back():
    api = SettingsApi(sources=[MemorySource({"nonsense": 1}, name="env")])
    api.settings  # built with no logger yet: the warning is held back
    root = FakeLog("arche")
    api.connect({LoggerProtocol: root})
    names = {(who, message) for who, _lv, message, _f in root.records}
    assert ("arche.settings", "unknown settings ignored") in names
    api.settings.set("log_level", "debug")
    assert root.records[-1][:3] == ("arche.settings", "info", "setting changed")


def test_connect_before_the_service_exists_also_works():
    root = FakeLog("arche")
    api = SettingsApi(sources=[MemorySource({"nonsense": 1})])
    api.connect({LoggerProtocol: root})
    api.connect({})  # nothing to receive: ignored
    api.settings
    assert any(
        who == "arche.settings" and msg == "unknown settings ignored"
        for who, _level, msg, _fields in root.records
    )
    assert api.missing({}) == ()  # the logger is optional


def test_default_composition_reads_options_and_environment(tmp_path, monkeypatch):
    toml_text = '[log]\nformat = "json"\nmax_files = 2\n'
    (tmp_path / "arche.toml").write_text(toml_text, encoding="utf-8")
    env_text = "ARCHE_LOG_MAX_FILES=3\nARCHE_LOG_COLOR=false\n"
    (tmp_path / ".env").write_text(env_text, encoding="utf-8")
    monkeypatch.setenv("ARCHE_LOG_MAX_FILES", "4")
    api = SettingsApi(
        options=SettingsOptions.of(
            config_file=tmp_path / "arche.toml",
            env_file=tmp_path / ".env",
            db_path=tmp_path / "state" / "s.sqlite3",
        )
    )
    s = api.settings
    assert s.layers() == ("default", "file:arche.toml", "dotenv:.env", "env", "sqlite", "override")
    assert s.get("log_format") == "json"  # file only
    assert s.get("log_color") is False  # .env over default
    assert s.get("log_max_files") == 4  # env beats .env beats file
    candidates = s.explain("log_max_files").candidates
    assert [c.layer for c in candidates] == ["env", "dotenv:.env", "file:arche.toml"]
    s.set("log_max_files", 8, persist=True)
    api.close()
    monkeypatch.setenv("ARCHE_LOG_MAX_FILES", "4")
    again = SettingsApi(options=SettingsOptions.of(db_path=tmp_path / "state" / "s.sqlite3"))
    assert again.settings.get("log_max_files") == 8  # persisted override sits above env
    assert isinstance(again.settings.history(), tuple) and len(again.settings.history()) == 1
    again.close()


def test_options_come_from_the_environment_by_default(tmp_path, monkeypatch):
    monkeypatch.setenv("ARCHE_SETTINGS_DB_PATH", str(tmp_path / "e.sqlite3"))
    monkeypatch.setenv("ARCHE_SETTINGS_STRICT", "true")
    monkeypatch.setenv("ARCHE_LOG_LEVEL", "error")
    api = SettingsApi()
    assert api.settings.strict is True
    assert api.settings.get("log_level") is Level.ERROR  # ARCHE_SETTINGS_* are not "unknown" keys
    assert Path(tmp_path / "e.sqlite3").exists()
    api.close()


def test_an_explicit_store_and_sources_win_over_options():
    store = SqliteSettingsStore(":memory:")
    options = SettingsOptions.of(db_path="/nonexistent/x.db")
    api = SettingsApi(sources=[], store=store, options=options)
    api.settings.set("log_level", "debug", persist=True)
    assert store.load() == {"log_level": "DEBUG"}


# -- the first real test of the connector idea: logging <-> settings -----------------------
def boot(environ):
    settings_api = SettingsApi(sources=[EnvSource(environ=environ)])
    log_api = LogApi()
    log_api.connect(settings_api.provided())  # logging reads its configuration from settings
    return settings_api, log_api


def test_logging_is_configured_from_settings_and_follows_runtime_changes():
    settings_api, log_api = boot({"ARCHE_LOG_LEVEL": "warning", "ARCHE_LOG_CONSOLE": "false"})
    root = log_api.logger()
    assert root.config.level is Level.WARNING and root.sinks == ()  # both came from the env layer
    assert not root.is_enabled_for("info")

    settings_api.settings.set("log_level", "debug")  # live: no rebuild, same logger object
    assert root.is_enabled_for("debug") and log_api.logger() is root

    settings_api.settings.reset("log_level")
    assert root.config.level is Level.WARNING
    log_api.close()


def test_settings_logs_through_logging_once_both_sides_are_connected():
    environ = {"ARCHE_LOG_LEVEL": "debug", "ARCHE_LOG_CONSOLE": "false", "ARCHE_NOPE": "1"}
    settings_api, log_api = boot(environ)
    root = log_api.logger()
    memory = MemorySink()
    root.add_sink(memory)
    settings_api.connect(log_api.provided())  # settings now logs through logging

    assert log_api.logger() is root  # wiring in this order never rebuilt it
    records = {r.message: r for r in memory.records}
    assert records["unknown settings ignored"].logger == "arche.settings"  # replayed
    assert records["unknown settings ignored"].fields["deferred"] is True
    assert records["unknown settings ignored"].fields["keys"] == ["nope"]

    settings_api.settings.set("log_max_files", 3)
    last = memory.records[-1]
    assert (last.logger, last.message, last.fields["key"], last.fields["new"]) == (
        "arche.settings",
        "setting changed",
        "log_max_files",
        3,
    )
    log_api.close()


def test_the_provided_logging_settings_cover_every_key_logging_reserved():
    settings_api, log_api = boot({})
    reserved = {ref.key for ref in LoggingConfig.specs()}
    assert {spec.key for spec in settings_api.settings.specs()} >= reserved
    accessor = settings_api.provided()[LoggingSettings]
    assert all(hasattr(accessor, key) for key in reserved)
    log_api.close()


def test_persisted_level_from_one_run_configures_logging_in_the_next(tmp_path):
    db = tmp_path / "s.sqlite3"
    first = SettingsApi(sources=[], store=SqliteSettingsStore(db))
    first.settings.set("log_level", "trace", persist=True)
    first.settings.set("log_console", False, persist=True)
    first.close()

    second = SettingsApi(sources=[], store=SqliteSettingsStore(db))
    log_api = LogApi()
    log_api.connect(second.provided())
    root = log_api.logger()
    assert root.config.level is Level.TRACE and root.sinks == ()
    log_api.close()
    second.close()


def test_listeners_can_react_to_changes_that_logging_cares_about():
    settings_api, log_api = boot({"ARCHE_LOG_CONSOLE": "false"})
    seen = []
    settings_api.settings.subscribe(seen.append, keys=["log_level"])
    settings_api.settings.set("log_level", "error")
    settings_api.settings.set("log_max_files", 2)
    assert [(c.key, c.new) for c in seen] == [("log_level", Level.ERROR)]
    log_api.close()


def test_add_sections_is_idempotent_and_ignores_repeats_within_one_batch():
    from arche.core import SettingRef, SettingsView

    class Extra(SettingsView):
        size = SettingRef("extra_size", 3, int, "A size.")

    class Extra2(SettingsView):
        other = SettingRef("extra_other", 1, int, "Another.")

    api = SettingsApi(sections=[])
    api.add_sections([(Extra, PoolSettings), (Extra, PoolSettings), (Extra2, None)])
    api.add_sections([(Extra, PoolSettings)])
    assert api.offers().count(PoolSettings) == 1
    assert api.settings.get("extra_size") == 3
    api.add_sections([(Extra, PoolSettings)])  # after the service exists: still a no-op
    late = type("Late", (SettingsView,), {"x": SettingRef("late_x", 9, int, "Late.")})
    api.add_sections([(late, None)])
    assert api.settings.get("late_x") == 9 and "late_x" in api.settings
