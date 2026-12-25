"""Auth as an engine extension: wiring, configuration, health, persistence, replaceable parts."""

import asyncio
from types import SimpleNamespace

import pytest
from auth_fakes import START, Clock, FakeProvider, build_engine, providers_of

from arche.core import Health, Status
from arche.engine import LifecycleError, MissingDependencyError
from arche.engine.presets import standard
from arche.ext.database import DatabaseProtocol
from arche.settings import EnvSource, SettingsApi
from nixstudio.auth import (
    MODULE,
    AuthApi,
    AuthConfig,
    AuthProtocol,
    AuthSettings,
    AuthUnavailableError,
    SqliteAccountStore,
)
from nixstudio.notebooks import NotebooksProtocol
from nixstudio.terminal import TerminalProtocol


def run(coro):
    return asyncio.run(coro)


def health_of(engine):
    async def main():
        async with engine:
            return (await engine.health()).components["nixstudio.auth"]

    return run(main())


# -- wiring -------------------------------------------------------------------------------
def test_the_module_declares_what_it_provides_needs_and_may_use():
    spec = AuthApi.spec
    assert spec.provides == (AuthProtocol,) and spec.requires == (DatabaseProtocol,)
    assert {p.__name__ for p in spec.optional} == {
        "AuthSettings",
        "LoggerProtocol",
        "NotebooksProtocol",
        "TerminalProtocol",
        "TelemetryProtocol",
        "WorkspaceProtocol",
    }
    assert AuthApi.sections == ((AuthConfig, AuthSettings),)


def test_the_engine_starts_the_database_notebooks_and_terminal_before_auth():
    engine, settings_api, _ = build_engine()
    order = engine.wire().order
    for earlier in ("arche.ext.database", "nixstudio.notebooks", "nixstudio.terminal"):
        assert order.index(earlier) < order.index("nixstudio.auth")
    keys = {s.key for s in settings_api.settings.specs() if s.key.startswith("auth_")}
    assert len(keys) == 27 and {"auth_mode", "auth_google_client_secret"} <= keys


def test_without_a_database_the_engine_refuses_to_wire():
    engine = standard(settings=SettingsApi(sources=[EnvSource(environ={})])).use(AuthApi())
    with pytest.raises((MissingDependencyError, LifecycleError)):
        engine.wire()


def test_the_schema_is_applied_when_the_engine_starts():
    engine, _, _ = build_engine()

    async def main():
        async with engine:
            database = engine.get(DatabaseProtocol)
            with database.read() as conn:
                tables = {
                    r[0]
                    for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
                }
            return database.schema_version(MODULE), tables

    version, tables = run(main())
    assert version == 2 and {"auth_users", "auth_sessions", "auth_logins", "auth_tokens"} <= tables


def test_it_erases_notebooks_and_terminals_when_those_modules_are_present():
    engine, _, api = build_engine()
    engine.wire()
    assert set(api.service._erasers) == {"notebooks", "terminal"}
    bare, _, bare_api = build_engine(notebooks=False, terminal=False)
    bare.wire()
    assert bare_api.service._erasers == {}


def test_extra_erasers_are_kept_beside_the_automatic_ones():
    class Mine:
        name = "mine"

        async def erase_owner(self, owner):
            return 0

    engine, _, api = build_engine(erasers=[Mine()])
    engine.wire()
    assert set(api.service._erasers) == {"mine", "notebooks", "terminal"}


# -- configuration ------------------------------------------------------------------------
def test_the_environment_configures_it_and_settings_can_change_it_live():
    engine, settings_api, _ = build_engine(
        {"ARCHE_AUTH_MODE": "open", "ARCHE_AUTH_COOKIE_NAME": "sid"}
    )

    async def main():
        async with engine:
            svc = engine.get(AuthProtocol)
            seen = (svc.mode, svc.cookie_name)
            settings_api.settings.set("auth_mode", "required")
            return seen, svc.mode, engine.get(AuthSettings).auth_cookie_name

    assert run(main()) == (("open", "sid"), "required", "sid")


def test_invalid_values_are_refused_by_settings_before_the_module_sees_them():
    engine, settings_api, _ = build_engine()

    async def main():
        async with engine:
            for key, bad in (
                ("auth_mode", "maybe"),
                ("auth_public_url", "localhost"),
                ("auth_cookie_name", "a b"),
                ("auth_session_ttl", 0),
            ):
                with pytest.raises(ValueError, match=key):
                    settings_api.settings.set(key, bad)

    run(main())


def test_the_client_secrets_are_hidden_where_settings_explain_themselves():
    engine, settings_api, _ = build_engine(
        {
            "ARCHE_AUTH_GITHUB_CLIENT_SECRET": "hunter2-very-secret",
            "ARCHE_AUTH_GITHUB_CLIENT_ID": "public-id",
        }
    )
    engine.wire()
    text = settings_api.settings.explain("auth_github_client_secret").render()
    assert "hunter2" not in text and "***" in text
    assert "public-id" in settings_api.settings.explain("auth_github_client_id").render()


def test_the_builtin_providers_switch_on_when_their_credentials_are_set():
    engine, settings_api, _ = build_engine(
        {
            "ARCHE_AUTH_GOOGLE_CLIENT_ID": "g",
            "ARCHE_AUTH_GOOGLE_CLIENT_SECRET": "s",
            "ARCHE_AUTH_PUBLIC_URL": "https://api.example.com",
        },
        providers=None,
    )

    async def main():
        async with engine:
            svc = engine.get(AuthProtocol)
            before = [(p.id, p.login_url) for p in svc.status().providers]
            settings_api.settings.set("auth_github_client_id", "h")
            settings_api.settings.set("auth_github_client_secret", "t")
            return before, [p.id for p in svc.status().providers], svc.status().secure_cookies

    before, after, secure = run(main())
    assert before == [("google", "https://api.example.com/api/auth/login/google")]
    assert after == ["google", "github"] and secure is True


# -- health -------------------------------------------------------------------------------
def test_health_reports_the_ways_in_and_the_counts():
    engine, _, _ = build_engine(providers=providers_of(FakeProvider()))
    health = health_of(engine)
    assert health.status is Status.OK
    assert dict(health.data) == {
        "mode": "required",
        "providers": ["fake"],
        "demo": True,
        "users": 0,
        "demo_users": 0,
        "sessions": 0,
        "pending_logins": 0,
    }


def test_health_is_degraded_when_nobody_could_sign_in_but_not_in_open_mode():
    nobody = {"ARCHE_AUTH_DEMO_ENABLED": "false"}
    degraded = health_of(build_engine(nobody, providers={})[0])
    assert degraded.status is Status.DEGRADED and "nobody can sign in" in degraded.detail
    assert (
        health_of(build_engine({**nobody, "ARCHE_AUTH_MODE": "open"}, providers={})[0]).status
        is Status.OK
    )
    assert (
        health_of(
            build_engine(
                {"ARCHE_AUTH_DEMO_ENABLED": "false"}, providers=providers_of(FakeProvider())
            )[0]
        ).status
        is Status.OK
    )


def test_health_is_down_without_a_database():
    assert AuthApi().health().status is Status.DOWN
    assert isinstance(AuthApi().health(), Health)


# -- persistence --------------------------------------------------------------------------
def test_sessions_survive_a_restart_and_what_expired_meanwhile_is_cleared_at_start(tmp_path):
    env = {"ARCHE_AUTH_DB": "x", "ARCHE_DB_PATH": str(tmp_path / "studio.sqlite3")}

    async def first():
        engine, _, _ = build_engine(env, clock=Clock())
        async with engine:
            svc = engine.get(AuthProtocol)
            member = await svc.demo_login()
            return member.token, member.user.id

    async def second(token, clock):
        engine, _, _ = build_engine(env, clock=clock)
        async with engine:
            svc = engine.get(AuthProtocol)
            return await svc.authenticate(token), svc.stats()

    token, owner = run(first())
    principal, stats = run(second(token, Clock(START + 60)))
    assert principal.owner == owner and stats.users == 1
    gone, stats = run(second(token, Clock(START + 90_000)))  # a day and an hour later
    assert gone is None and (stats.users, stats.sessions) == (0, 0)


def test_only_hashes_of_secrets_reach_the_database(tmp_path):
    env = {"ARCHE_DB_PATH": str(tmp_path / "s.sqlite3")}
    engine, _, _ = build_engine(env)

    async def main():
        async with engine:
            result = await engine.get(AuthProtocol).demo_login()
            database = engine.get(DatabaseProtocol)
            with database.read() as conn:
                rows = [tuple(r) for r in conn.execute("SELECT * FROM auth_sessions")]
            return result.token, rows

    token, rows = run(main())
    assert rows and all(token not in str(cell) for row in rows for cell in row)
    assert (tmp_path / "s.sqlite3").read_bytes().find(token.encode()) == -1


# -- replaceable parts --------------------------------------------------------------------
def test_the_storage_can_be_replaced_through_the_port():
    stores = []

    def factory(database):
        store = SqliteAccountStore(database)
        stores.append(store)
        return store

    engine, _, _ = build_engine(
        auth=AuthApi(providers=providers_of(FakeProvider()), store_factory=factory, clock=Clock())
    )

    async def main():
        async with engine:
            await engine.get(AuthProtocol).demo_login()

    run(main())
    assert len(stores) == 1


def test_connecting_twice_does_not_register_the_schema_or_build_the_store_twice():
    engine, _, api = build_engine()
    engine.wire()
    database = engine.get(DatabaseProtocol)
    api.connect({DatabaseProtocol: database})
    assert list(database._registry).count(MODULE) == 1


def test_late_modules_are_picked_up_without_rebuilding_the_service():
    api = AuthApi(providers=providers_of(FakeProvider()))
    service = api.service
    assert api.service is service and service._erasers == {}
    api.connect(
        {NotebooksProtocol: SimpleNamespace(erase_owner=None), TerminalProtocol: SimpleNamespace()}
    )
    assert api.service is service and set(service._erasers) == {"notebooks", "terminal"}


def test_it_works_standalone_with_explicit_settings_which_beat_the_engines():
    api = AuthApi(SimpleNamespace(auth_mode="open"), providers={})
    api.connect({AuthSettings: SimpleNamespace(auth_mode="required")})
    assert api.service.mode == "open"
    with pytest.raises(AuthUnavailableError):
        api.service.stats()
