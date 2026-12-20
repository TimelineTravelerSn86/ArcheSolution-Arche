"""Test-wide setup."""

import os

import pytest


@pytest.fixture(autouse=True)
def _hermetic_arche_environment(monkeypatch):
    """Keep the developer's shell out of the tests.

    devenv (and a ``.env`` file) legitimately export ``ARCHE_*`` variables such as
    ``ARCHE_SETTINGS_CONFIG_FILE``; a test that builds ``SettingsApi()`` would otherwise read
    the real project config. Tests that want a variable set it themselves.
    """
    for name in [name for name in os.environ if name.upper().startswith("ARCHE_")]:
        monkeypatch.delenv(name)
