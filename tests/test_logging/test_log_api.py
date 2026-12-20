import logging as stdlib
from types import SimpleNamespace

from arche.core import Handle, contract_of
from arche.logging import (
    Level,
    LogApi,
    Logger,
    LoggerProtocol,
    LoggingSettings,
    MemorySink,
    install_stdlib_bridge,
)


def test_spec_declares_what_is_provided_and_optional():
    spec = LogApi.spec
    assert spec.provides == (LoggerProtocol,)
    assert spec.requires == () and spec.optional == (LoggingSettings,)


def test_provided_logger_and_children():
    api = LogApi(SimpleNamespace(log_console=False))
    root = api.provided()[LoggerProtocol]
    assert isinstance(root, Logger)
    assert api.logger("settings").name == "arche.settings"
    api.close()


def test_connect_receives_settings_and_rebuilds():
    api = LogApi(SimpleNamespace(log_console=False))
    first = api.logger()
    api.connect({LoggingSettings: SimpleNamespace(log_console=False, log_level="ERROR")})
    second = api.logger()
    assert second is not first and second.config.level is Level.ERROR
    assert api.missing({}) == ()
    api.close()


def test_handle_token_round_trip_and_compatibility():
    (handle,) = LogApi.spec.handles()
    again = Handle.from_token(handle.to_token())
    assert again == handle
    assert again.accepts(LoggerProtocol)
    assert not again.accepts(LoggingSettings)
    assert contract_of(LoggerProtocol) != contract_of(LoggingSettings)


def test_stdlib_bridge_forwards_records_and_can_be_removed():
    sink = MemorySink()
    log = Logger("arche", SimpleNamespace(log_level="DEBUG"), sinks=[sink])
    root = stdlib.getLogger("bridge-test-root")
    root.propagate = False
    bridge = install_stdlib_bridge(log, root=root, root_level=stdlib.DEBUG)
    try:
        stdlib.getLogger("bridge-test-root").info("from stdlib %s", "lib")
        try:
            raise KeyError("k")
        except KeyError:
            root.exception("oops")
    finally:
        root.removeHandler(bridge)
    info, error = sink.records
    assert (info.message, info.level, info.logger) == (
        "from stdlib lib",
        Level.INFO,
        "arche.bridge-test-root",
    )
    assert error.level is Level.ERROR and error.exception and "KeyError" in error.exception
