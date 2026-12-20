"""API tokens on the real stack: made by a signed-in member, limited to scopes, always ending."""

import pytest
from auth_fakes import scenario
from test_auth_service import DAY, other, sign_in

from nixstudio.auth import (
    SCOPES,
    AuthSessionNotFoundError,
    AuthTokenNotFoundError,
    InsufficientScopeError,
    InvalidTokenRequestError,
    NotAuthenticatedError,
    TokenLimitError,
    TokenNotAllowedError,
    hash_token,
    scope_for_method,
)


async def member(svc, ctx, provider=None):
    """A signed-in member as a request with a session cookie would see them."""
    _, result = await sign_in(svc, ctx, provider=provider)
    principal = await svc.authenticate(result.token)
    assert principal is not None and principal.session is not None
    return principal


async def second_member(svc, ctx):
    """Another person, signing in through the same (fake) provider."""
    grace = other()
    svc._factories["fake"] = lambda config: grace
    return await member(svc, ctx, provider=grace)


# -- which scope a request needs ----------------------------------------------------------
@pytest.mark.parametrize("method", ["GET", "HEAD", "OPTIONS", "TRACE", "get"])
def test_requests_that_only_look_need_the_read_scope(method):
    assert scope_for_method(method) == "read"


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "post"])
def test_every_other_request_needs_the_write_scope(method):
    assert scope_for_method(method) == "write"


# -- making a token -----------------------------------------------------------------------
@scenario()
async def test_a_member_makes_a_token_and_it_authenticates_as_them_within_its_scopes(svc, ctx):
    ada = await member(svc, ctx)
    issued = await svc.create_token(ada, "CI runner", ["run", "read"])
    assert issued.secret.startswith("nxs_") and len(issued.secret) == 47
    record = issued.record
    assert (record.name, record.scopes, record.hint) == (
        "CI runner",
        ("read", "run"),
        issued.secret[-4:],
    )
    assert record.created_at == ctx.clock.now and record.last_used_at is None
    assert record.expires_at == ctx.clock.now + 90 * DAY  # the default lifetime

    found = await svc.authenticate_token(issued.secret)
    assert found is not None and found.session is None
    assert found.owner == ada.owner and found.token.id == record.id
    assert found.allows("read") and found.allows("run") and not found.allows("write")
    assert svc.stats().tokens == 1


@scenario()
async def test_the_secret_is_shown_once_and_what_is_listed_or_stored_cannot_be_used(svc, ctx):
    ada = await member(svc, ctx)
    issued = await svc.create_token(ada, "one", ["read"])
    assert issued.to_dict()["token"] == issued.secret
    listed = await svc.tokens(ada)
    assert [t.to_dict() for t in listed] == [issued.record.to_dict()]
    assert "token" not in listed[0].to_dict() and issued.secret not in repr(listed)
    # what the database keeps (the hash) is not something anyone can present instead
    assert await svc.authenticate_token("nxs_" + hash_token(issued.secret)) is None
    assert await svc.authenticate_token(hash_token(issued.secret)) is None


@scenario()
async def test_a_token_is_not_a_session_and_a_session_is_not_a_token(svc, ctx):
    _, result = await sign_in(svc, ctx)
    ada = await svc.authenticate(result.token)
    issued = await svc.create_token(ada, "x", ["read"])
    assert await svc.authenticate(issued.secret) is None  # as a cookie value: unknown
    assert await svc.authenticate_token(result.token) is None  # as a bearer: not one of ours


@scenario()
async def test_scopes_are_checked_deduplicated_and_kept_in_a_fixed_order(svc, ctx):
    ada = await member(svc, ctx)
    issued = await svc.create_token(ada, "all", ["run", "write", "read", "run"])
    assert issued.record.scopes == SCOPES == ("read", "write", "run")
    for bad in (["admin"], ["read", "everything"]):
        with pytest.raises(InvalidTokenRequestError, match="unknown scope"):
            await svc.create_token(ada, "x", bad)
    with pytest.raises(InvalidTokenRequestError, match="at least one scope"):
        await svc.create_token(ada, "x", [])


@scenario()
async def test_a_token_needs_a_readable_name_of_a_sensible_length(svc, ctx):
    ada = await member(svc, ctx)
    with pytest.raises(InvalidTokenRequestError, match="name"):
        await svc.create_token(ada, "  \n\t ", ["read"])
    tidy = await svc.create_token(ada, "  my\n  laptop\x00\x07  ", ["read"])
    assert tidy.record.name == "my laptop"
    long = await svc.create_token(ada, "é" * 200, ["read"])
    assert long.record.name == "é" * 80


@scenario()
async def test_a_token_always_ends_within_the_configured_longest_lifetime(svc, ctx):
    ada = await member(svc, ctx)
    week = await svc.create_token(ada, "w", ["read"], ttl=7 * DAY)
    assert week.record.expires_at == ctx.clock.now + 7 * DAY
    year = await svc.create_token(ada, "y", ["read"], ttl=365 * DAY)
    assert year.record.expires_at == ctx.clock.now + 365 * DAY
    for bad in (0, -5, 365 * DAY + 1):
        with pytest.raises(InvalidTokenRequestError, match="at most 365 days"):
            await svc.create_token(ada, "x", ["read"], ttl=bad)


@scenario({"ARCHE_AUTH_TOKEN_TTL": str(10 * DAY), "ARCHE_AUTH_TOKEN_MAX_TTL": str(30 * DAY)})
async def test_the_default_and_the_longest_lifetime_come_from_settings(svc, ctx):
    ada = await member(svc, ctx)
    assert (
        await svc.create_token(ada, "d", ["read"])
    ).record.expires_at == ctx.clock.now + 10 * DAY
    with pytest.raises(InvalidTokenRequestError, match="at most 30 days"):
        await svc.create_token(ada, "x", ["read"], ttl=31 * DAY)


@scenario({"ARCHE_AUTH_TOKEN_TTL": str(100 * DAY), "ARCHE_AUTH_TOKEN_MAX_TTL": str(30 * DAY)})
async def test_a_default_longer_than_the_longest_is_cut_back_to_it(svc, ctx):
    ada = await member(svc, ctx)
    issued = await svc.create_token(ada, "d", ["read"])
    assert issued.record.expires_at == ctx.clock.now + 30 * DAY


@scenario({"ARCHE_AUTH_MAX_TOKENS": "2"})
async def test_an_account_may_hold_only_so_many_tokens_and_revoking_makes_room(svc, ctx):
    ada = await member(svc, ctx)
    first = await svc.create_token(ada, "1", ["read"])
    await svc.create_token(ada, "2", ["read"])
    with pytest.raises(TokenLimitError, match="already has 2"):
        await svc.create_token(ada, "3", ["read"])
    assert svc.stats().tokens == 2  # the refused one left nothing behind
    await svc.revoke_token(ada, first.record.id)
    await svc.create_token(ada, "3", ["read"])
    grace = await second_member(svc, ctx)  # the limit is per account
    await svc.create_token(grace, "mine", ["read"])


# -- who may have and manage tokens -------------------------------------------------------
@scenario()
async def test_demo_and_local_accounts_have_no_tokens(svc, ctx):
    demo = await svc.authenticate((await svc.demo_login()).token)
    with pytest.raises(TokenNotAllowedError, match="signed-in members"):
        await svc.create_token(demo, "x", ["read"])
    assert await svc.tokens(demo) == ()


@scenario({"ARCHE_AUTH_MODE": "open"})
async def test_the_built_in_local_user_has_no_tokens_either(svc, ctx):
    local = await svc.resolve(None)
    with pytest.raises(TokenNotAllowedError):
        await svc.create_token(local, "x", ["read"])


@scenario()
async def test_a_token_cannot_manage_tokens_sessions_or_the_account(svc, ctx):
    ada = await member(svc, ctx)
    issued = await svc.create_token(ada, "all", list(SCOPES))
    via_token = await svc.authenticate_token(issued.secret)
    with pytest.raises(TokenNotAllowedError, match="cannot manage"):
        await svc.create_token(via_token, "more", ["read"])  # a leaked token cannot breed
    with pytest.raises(TokenNotAllowedError):
        await svc.tokens(via_token)
    with pytest.raises(TokenNotAllowedError):
        await svc.revoke_token(via_token, issued.record.id)
    with pytest.raises(TokenNotAllowedError):
        await svc.sessions(via_token)
    with pytest.raises(TokenNotAllowedError):
        await svc.revoke_session(via_token, ada.session.id)
    with pytest.raises(TokenNotAllowedError):
        await svc.delete_account(via_token)
    assert (
        await svc.authenticate(  # nothing above changed anything
            (await sign_in(svc, ctx))[1].token
        )
        is not None
        and svc.stats().users == 1
        and svc.stats().tokens == 1
    )


@scenario()
async def test_one_account_cannot_see_or_revoke_the_tokens_of_another(svc, ctx):
    ada = await member(svc, ctx)
    grace = await second_member(svc, ctx)
    adas = await svc.create_token(ada, "ada's", ["read"])
    assert await svc.tokens(grace) == ()
    with pytest.raises(AuthTokenNotFoundError, match="no API token"):
        await svc.revoke_token(grace, adas.record.id)
    assert await svc.authenticate_token(adas.secret) is not None


@scenario()
async def test_tokens_are_listed_newest_first(svc, ctx):
    ada = await member(svc, ctx)
    names = []
    for name in ("a", "b", "c"):
        ctx.clock.advance(1)
        await svc.create_token(ada, name, ["read"])
        names.append(name)
    assert [t.name for t in await svc.tokens(ada)] == ["c", "b", "a"]


# -- using one ----------------------------------------------------------------------------
@scenario()
async def test_what_is_not_a_token_is_turned_away_quietly(svc, ctx):
    for bad in (None, "", "nxs_", "nxs_unknown", "x" * 300, "nxs_" + "x" * 300, "bearer"):
        assert await svc.authenticate_token(bad) is None


@scenario()
async def test_last_use_is_recorded_but_not_on_every_request(svc, ctx):
    ada = await member(svc, ctx)
    issued = await svc.create_token(ada, "x", ["read"])
    start = ctx.clock.now
    first = await svc.authenticate_token(issued.secret)
    assert first.token.last_used_at == start
    ctx.clock.advance(10)
    quick = await svc.authenticate_token(issued.secret)
    assert quick.token.last_used_at == start  # within the touch interval: no write
    ctx.clock.advance(300)
    later = await svc.authenticate_token(issued.secret)
    assert later.token.last_used_at == ctx.clock.now
    assert (await svc.tokens(ada))[0].last_used_at == ctx.clock.now


@scenario()
async def test_an_expired_token_stops_working_and_is_removed(svc, ctx):
    ada = await member(svc, ctx)
    issued = await svc.create_token(ada, "short", ["read"], ttl=100)
    ctx.clock.advance(99)
    assert await svc.authenticate_token(issued.secret) is not None
    ctx.clock.advance(1)
    assert await svc.authenticate_token(issued.secret) is None
    assert svc.stats().tokens == 0


@scenario()
async def test_a_revoked_token_stops_working_at_once(svc, ctx):
    ada = await member(svc, ctx)
    issued = await svc.create_token(ada, "x", ["read"])
    assert await svc.authenticate_token(issued.secret) is not None
    await svc.revoke_token(ada, issued.record.id)
    assert await svc.authenticate_token(issued.secret) is None


@scenario()
async def test_signing_out_does_not_end_a_token_but_deleting_the_account_does(svc, ctx):
    ada = await member(svc, ctx)
    issued = await svc.create_token(ada, "x", ["read"])
    await svc.logout(ada)
    assert await svc.authenticate_token(issued.secret) is not None
    await svc.delete_account(await member(svc, ctx))
    assert await svc.authenticate_token(issued.secret) is None
    assert svc.stats().tokens == 0 and svc.stats().users == 0


@scenario()
async def test_revoking_something_that_is_not_there_says_so(svc, ctx):
    ada = await member(svc, ctx)
    with pytest.raises(AuthTokenNotFoundError):
        await svc.revoke_token(ada, "nope")
    with pytest.raises(AuthSessionNotFoundError):  # sessions and tokens are separate namespaces
        await svc.revoke_session(ada, "nope")


# -- scopes -------------------------------------------------------------------------------
@scenario()
async def test_a_session_may_do_anything_and_a_token_only_what_it_was_given(svc, ctx):
    ada = await member(svc, ctx)
    for scope in SCOPES:
        svc.require_scope(ada, scope)
    narrow = await svc.authenticate_token((await svc.create_token(ada, "r", ["read"])).secret)
    svc.require_scope(narrow, "read")
    for scope in ("write", "run"):
        with pytest.raises(InsufficientScopeError, match=scope) as refusal:
            svc.require_scope(narrow, scope)
        assert refusal.value.scope == scope


@scenario()
async def test_scopes_are_independent_run_does_not_include_read_or_write(svc, ctx):
    ada = await member(svc, ctx)
    runner = await svc.authenticate_token((await svc.create_token(ada, "r", ["run"])).secret)
    assert runner.allows("run") and not runner.allows("read") and not runner.allows("write")


@scenario()
async def test_an_unauthenticated_open_mode_visitor_is_not_limited_by_scopes(svc, ctx):
    with pytest.raises(NotAuthenticatedError):
        await svc.resolve(None)


# -- tidying up ---------------------------------------------------------------------------
@scenario()
async def test_purging_removes_expired_tokens_and_reports_them(svc, ctx):
    ada = await member(svc, ctx)
    await svc.create_token(ada, "short", ["read"], ttl=60)
    keep = await svc.create_token(ada, "long", ["read"], ttl=10 * DAY)
    ctx.clock.advance(120)
    report = await svc.purge()
    assert report.tokens == 1 and svc.stats().tokens == 1
    assert await svc.authenticate_token(keep.secret) is not None
