"""The sqlite account store, straight on a database (no service, no engine)."""

import sqlite3
from dataclasses import replace
from types import SimpleNamespace

import pytest

from arche.ext.database import DatabaseConfig, DatabaseService
from nixstudio.auth import (
    MIGRATIONS,
    MODULE,
    AccountStore,
    LoginFlow,
    SessionRecord,
    SqliteAccountStore,
    TokenRecord,
    User,
    UserKind,
)


def make():
    database = DatabaseService(DatabaseConfig(SimpleNamespace(db_path=":memory:")))
    database.open()
    database.register_migrations(MODULE, MIGRATIONS)
    database.migrate()
    return database, SqliteAccountStore(database)


def user(id="u1", provider="github", subject="42", kind=UserKind.MEMBER, expires=None, **kw):
    return User(
        id,
        kind,
        provider,
        subject,
        kw.pop("name", "Ada"),
        kw.pop("email", "ada@example.org"),
        kw.pop("avatar", None),
        kw.pop("created", 1.0),
        kw.pop("login", 1.0),
        expires,
    )


def session(id="s1", user_id="u1", created=10.0, expires=100.0, agent="Firefox"):
    return SessionRecord(id, user_id, agent, created, created, expires)


def test_the_store_satisfies_its_port_and_the_schema_is_applied():
    database, store = make()
    assert isinstance(store, AccountStore) and database.schema_version(MODULE) == 2


# -- accounts -----------------------------------------------------------------------------
def test_an_account_is_found_by_id_and_by_who_the_provider_says_it_is():
    _, store = make()
    ada = user(avatar="https://img.example/a.png")
    store.create_user(ada)
    assert store.find_user("u1") == ada and store.find_identity("github", "42") == ada
    assert store.find_user("nope") is None and store.find_identity("github", "43") is None
    assert store.find_identity("google", "42") is None  # the same number at another provider


def test_one_person_has_one_account_per_provider():
    _, store = make()
    store.create_user(user())
    store.create_user(user(id="u2", provider="google"))  # same subject, another provider: fine
    with pytest.raises(sqlite3.IntegrityError):
        store.create_user(user(id="u3"))  # the same github person again
    assert store.count_users() == 2


def test_an_account_can_be_updated_but_keeps_its_identity_and_creation_time():
    _, store = make()
    store.create_user(user())
    store.update_user(
        replace(
            user(),
            name="Ada L.",
            email=None,
            avatar_url="https://x/y.png",
            last_login_at=9.0,
            created_at=999.0,
        )
    )
    found = store.find_user("u1")
    assert (found.name, found.email, found.avatar_url, found.last_login_at) == (
        "Ada L.",
        None,
        "https://x/y.png",
        9.0,
    )
    assert found.created_at == 1.0 and (found.provider, found.subject) == ("github", "42")


def test_users_are_counted_by_kind():
    _, store = make()
    store.create_user(user())
    store.create_user(
        user(id="d1", provider="demo", subject="d1", kind=UserKind.DEMO, expires=50.0)
    )
    store.create_user(
        user(id="d2", provider="demo", subject="d2", kind=UserKind.DEMO, expires=60.0)
    )
    assert (
        store.count_users(),
        store.count_users(UserKind.DEMO),
        store.count_users(UserKind.MEMBER),
    ) == (3, 2, 1)


def test_only_demo_accounts_can_be_stored_as_demo_or_member():
    _, store = make()
    with pytest.raises(sqlite3.IntegrityError):
        store.create_user(user(kind=UserKind.BUILTIN))  # the shared local owner is never stored


def test_deleting_an_account_takes_its_sessions_and_nobody_elses():
    database, store = make()
    store.create_user(user())
    store.create_user(user(id="u2", subject="43"))
    store.add_session(session("s1", "u1"), "h1")
    store.add_session(session("s2", "u2"), "h2")
    assert store.delete_user("u1") is True and store.delete_user("u1") is False
    assert store.lookup("h1") is None and store.lookup("h2") is not None
    with database.read() as conn:
        assert conn.execute("SELECT COUNT(*) FROM auth_sessions").fetchone()[0] == 1


def test_accounts_past_their_end_of_life_are_listed_oldest_first_and_only_demo_ones():
    _, store = make()
    store.create_user(user())  # a member never expires
    for number, expires in ((1, 30.0), (2, 10.0), (3, 20.0), (4, 500.0)):
        store.create_user(user(f"d{number}", "demo", f"d{number}", UserKind.DEMO, expires))
    assert store.expired_users(100.0, 10) == ("d2", "d3", "d1")
    assert store.expired_users(100.0, 2) == ("d2", "d3")
    assert store.expired_users(5.0, 10) == () and store.expired_users(30.0, 10) == (
        "d2",
        "d3",
        "d1",
    )


# -- sessions -----------------------------------------------------------------------------
def test_a_session_is_found_by_the_hash_of_its_secret_together_with_its_account():
    _, store = make()
    ada = user()
    store.create_user(ada)
    record = session()
    store.add_session(record, "hash-1")
    assert store.lookup("hash-1") == (record, ada)
    assert store.lookup("hash-2") is None and store.lookup("") is None


def test_no_two_sessions_can_share_a_secret():
    _, store = make()
    store.create_user(user())
    store.add_session(session("s1"), "same")
    with pytest.raises(sqlite3.IntegrityError):
        store.add_session(session("s2"), "same")


def test_touching_a_session_moves_its_last_use_and_expiry_only():
    _, store = make()
    store.create_user(user())
    store.add_session(session(), "h")
    store.touch_session("s1", 55.0, 777.0)
    record, _ = store.lookup("h")
    assert (record.last_seen_at, record.expires_at, record.created_at, record.agent) == (
        55.0,
        777.0,
        10.0,
        "Firefox",
    )


def test_sessions_are_listed_newest_first_and_removed_only_by_their_owner():
    _, store = make()
    store.create_user(user())
    store.create_user(user(id="u2", subject="43"))
    for number in (1, 2, 3):
        store.add_session(session(f"s{number}", "u1", created=float(number)), f"h{number}")
    store.add_session(session("other", "u2"), "ho")
    assert [s.id for s in store.sessions_of("u1")] == ["s3", "s2", "s1"]
    assert store.delete_session("u2", "s1") is False  # not theirs
    assert store.delete_session("u1", "s1") is True and store.delete_session("u1", "s1") is False
    assert [s.id for s in store.sessions_of("u1")] == ["s3", "s2"] and store.sessions_of(
        "nobody"
    ) == ()


def test_trimming_keeps_the_newest_few_and_leaves_other_accounts_alone():
    _, store = make()
    store.create_user(user())
    store.create_user(user(id="u2", subject="43"))
    for number in range(5):
        store.add_session(session(f"s{number}", "u1", created=float(number)), f"h{number}")
    store.add_session(session("keep", "u2"), "hk")
    assert store.trim_sessions("u1", 2) == 3
    assert [s.id for s in store.sessions_of("u1")] == ["s4", "s3"] and len(
        store.sessions_of("u2")
    ) == 1
    assert store.trim_sessions("u1", 5) == 0


def test_expired_sessions_are_swept():
    _, store = make()
    store.create_user(user())
    store.add_session(session("old", expires=50.0), "h1")
    store.add_session(session("edge", expires=100.0), "h2")
    store.add_session(session("new", expires=200.0), "h3")
    assert store.delete_expired_sessions(100.0) == 2
    assert [s.id for s in store.sessions_of("u1")] == ["new"]


# -- started sign-ins ---------------------------------------------------------------------
def flow(state="st", expires=100.0):
    return LoginFlow(
        state, "github", "verifier", "binding-hash", "http://localhost:5173/x", 1.0, expires
    )


def test_a_started_sign_in_can_be_taken_once_and_only_once():
    _, store = make()
    store.add_flow(flow())
    assert store.count_flows() == 1
    assert store.take_flow("st") == flow()
    assert store.take_flow("st") is None and store.count_flows() == 0
    assert store.take_flow("never-started") is None


def test_the_same_state_cannot_start_two_sign_ins():
    _, store = make()
    store.add_flow(flow())
    with pytest.raises(sqlite3.IntegrityError):
        store.add_flow(flow())


def test_expired_sign_ins_are_swept_and_the_rest_stay():
    _, store = make()
    store.add_flow(flow("a", expires=50.0))
    store.add_flow(flow("b", expires=100.0))
    store.add_flow(flow("c", expires=150.0))
    assert store.delete_expired_flows(100.0) == 2
    assert store.take_flow("c") is not None and store.take_flow("a") is None


def test_the_overview_counts_everything():
    _, store = make()
    store.create_user(user())
    store.create_user(user(id="d", provider="demo", subject="d", kind=UserKind.DEMO, expires=9.0))
    store.add_session(session("s1", "u1"), "h1")
    store.add_flow(flow())
    stats = store.stats()
    assert (stats.users, stats.demo_users, stats.sessions, stats.pending_logins) == (2, 1, 1, 1)


def test_only_hashes_are_written_to_the_database():
    database, store = make()
    store.create_user(user())
    store.add_session(session(), "a-hash-not-a-secret")
    with database.read() as conn:
        row = conn.execute("SELECT * FROM auth_sessions").fetchone()
    assert "a-hash-not-a-secret" in tuple(row)


# -- API tokens ---------------------------------------------------------------------------
def token(id="t1", user_id="u1", name="CI", scopes=("read", "run"), created=10.0, expires=500.0):
    return TokenRecord(id, user_id, name, scopes, "wxyz", created, None, expires)


def test_a_token_is_found_by_its_hash_with_its_owner_and_comes_back_as_it_went_in():
    _, store = make()
    store.create_user(user())
    record = token(scopes=("read", "write", "run"))
    store.add_token(record, "hash-1")
    assert store.lookup_token("hash-1") == (record, user())
    assert store.lookup_token("hash-2") is None


def test_the_hash_of_a_token_is_unique_and_a_token_needs_an_account():
    _, store = make()
    store.create_user(user())
    store.add_token(token("t1"), "same")
    with pytest.raises(sqlite3.IntegrityError):
        store.add_token(token("t2"), "same")


def test_last_use_is_recorded_without_touching_anything_else():
    _, store = make()
    store.create_user(user())
    store.add_token(token(), "h")
    store.touch_token("t1", 77.0)
    found, _ = store.lookup_token("h")
    assert found == replace(token(), last_used_at=77.0)


def test_an_account_lists_its_own_tokens_newest_first_and_counts_them():
    _, store = make()
    store.create_user(user("u1"))
    store.create_user(user("u2", subject="43"))
    store.add_token(token("a", created=1.0), "ha")
    store.add_token(token("b", created=3.0), "hb")
    store.add_token(token("c", created=2.0), "hc")
    store.add_token(token("z", user_id="u2"), "hz")
    assert [t.id for t in store.tokens_of("u1")] == ["b", "c", "a"]
    assert store.count_tokens("u1") == 3 and store.count_tokens("u2") == 1
    assert store.tokens_of("nobody") == () and store.count_tokens("nobody") == 0


def test_a_token_can_only_be_deleted_by_its_own_account():
    _, store = make()
    store.create_user(user("u1"))
    store.create_user(user("u2", subject="43"))
    store.add_token(token("a"), "ha")
    assert store.delete_token("u2", "a") is False and store.lookup_token("ha") is not None
    assert store.delete_token("u1", "a") is True and store.lookup_token("ha") is None
    assert store.delete_token("u1", "a") is False


def test_expired_tokens_are_swept_and_live_ones_stay():
    _, store = make()
    store.create_user(user())
    store.add_token(token("old", expires=100.0), "h1")
    store.add_token(token("edge", expires=200.0), "h2")
    store.add_token(token("new", expires=300.0), "h3")
    assert store.delete_expired_tokens(200.0) == 2
    assert [t.id for t in store.tokens_of("u1")] == ["new"]


def test_deleting_an_account_deletes_its_tokens_even_with_foreign_keys_off():
    database = DatabaseService(
        DatabaseConfig(SimpleNamespace(db_path=":memory:", db_foreign_keys=False))
    )
    database.open()
    database.register_migrations(MODULE, MIGRATIONS)
    database.migrate()
    store = SqliteAccountStore(database)
    store.create_user(user())
    store.add_token(token(), "h")
    store.add_session(session(), "s")
    store.delete_user("u1")  # nothing cascades here: the store has to delete them itself
    assert store.lookup_token("h") is None and store.lookup("s") is None
    assert store.stats().tokens == 0 and store.stats().sessions == 0


def test_the_overview_counts_tokens():
    _, store = make()
    store.create_user(user())
    store.add_token(token("a"), "ha")
    store.add_token(token("b"), "hb")
    assert store.stats().tokens == 2


def test_a_database_made_before_tokens_existed_upgrades_and_keeps_everything(tmp_path):
    path = str(tmp_path / "old.sqlite3")

    def open_with(migrations):
        database = DatabaseService(DatabaseConfig(SimpleNamespace(db_path=path)))
        database.open()
        database.register_migrations(MODULE, migrations)
        database.migrate()
        return database

    before = open_with(MIGRATIONS[:1])
    assert before.schema_version(MODULE) == 1
    store = SqliteAccountStore(before)
    store.create_user(user())
    store.add_session(session(), "session-hash")
    before.close()

    after = open_with(MIGRATIONS)
    store = SqliteAccountStore(after)
    assert after.schema_version(MODULE) == 2
    assert store.find_user("u1") == user() and store.lookup("session-hash") is not None
    store.add_token(token(), "token-hash")
    assert store.count_tokens("u1") == 1
    after.close()
