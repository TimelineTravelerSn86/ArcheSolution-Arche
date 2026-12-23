"""The auth service on the real stack (database, notebooks, terminal) with a fake provider."""

import pytest
from auth_fakes import START, Clock, FakeProvider, providers_of, scenario

from nixstudio.auth import (
    BUILTIN_OWNER,
    AuthBusyError,
    AuthSessionNotFoundError,
    AuthUnavailableError,
    DemoDisabledError,
    DemoLimitError,
    LoginError,
    NotAuthenticatedError,
    OriginNotAllowedError,
    Principal,
    ProviderError,
    ProviderIdentity,
    UnknownProviderError,
    UserKind,
    pkce_challenge,
)
from nixstudio.notebooks import CellDraft

DAY = 86_400.0


async def sign_in(svc, ctx, redirect=None, agent="Firefox/1", provider=None):
    """A whole sign-in as the browser would do it. Returns (start, result)."""
    provider = provider or ctx.provider
    start = await svc.begin_login(provider.name, redirect)
    result = await svc.complete_login(
        provider.name, code="code-1", state=provider.state, binding=start.binding, agent=agent
    )
    return start, result


def other(
    subject="subject-2", name="Grace Hopper", email="grace@example.org", provider_name="fake"
):
    return FakeProvider(ProviderIdentity(subject, name, email), name=provider_name)


# -- starting a sign-in -------------------------------------------------------------------
@scenario()
async def test_starting_sends_the_browser_to_the_provider_with_state_and_a_pkce_challenge(svc, ctx):
    start = await svc.begin_login("fake")
    sent = ctx.provider.authorized[0]
    assert start.url == "https://idp.example/authorize?state=" + sent["state"]
    assert sent["redirect_uri"] == "http://localhost:8000/api/auth/callback/fake"
    assert len(sent["state"]) == 43 and len(sent["challenge"]) == 43
    assert start.binding not in (sent["state"], sent["challenge"]) and start.max_age == 600
    assert svc.stats().pending_logins == 1


@scenario()
async def test_the_challenge_the_provider_saw_belongs_to_the_verifier_used_to_finish(svc, ctx):
    await sign_in(svc, ctx)
    call = ctx.provider.calls[0]
    assert pkce_challenge(call["verifier"]) == ctx.provider.authorized[0]["challenge"]
    assert (call["code"], call["redirect_uri"]) == (
        "code-1",
        "http://localhost:8000/api/auth/callback/fake",
    )


@scenario()
async def test_every_sign_in_gets_fresh_secrets(svc, ctx):
    first, second = await svc.begin_login("fake"), await svc.begin_login("fake")
    states = {a["state"] for a in ctx.provider.authorized}
    assert len(states) == 2 and first.binding != second.binding and svc.stats().pending_logins == 2


@scenario()
async def test_a_provider_that_is_not_configured_is_refused_and_nothing_is_stored(svc, ctx):
    with pytest.raises(UnknownProviderError, match="'github'"):
        await svc.begin_login("github")
    with pytest.raises(UnknownProviderError):
        await svc.complete_login("github", code="c", state="s", binding="b")
    assert svc.stats().pending_logins == 0


@scenario({"ARCHE_AUTH_MAX_PENDING_LOGINS": "2"})
async def test_only_so_many_sign_ins_can_be_in_progress_and_expired_ones_make_room(svc, ctx):
    await svc.begin_login("fake")
    await svc.begin_login("fake")
    with pytest.raises(AuthBusyError, match="too many sign-ins"):
        await svc.begin_login("fake")
    ctx.clock.advance(601)  # the two have expired; the next start tidies up first
    await svc.begin_login("fake")
    assert svc.stats().pending_logins == 1


@scenario({"ARCHE_AUTH_PURGE_INTERVAL": "1000"})
async def test_tidying_up_alongside_sign_ins_happens_at_most_once_per_interval(svc, ctx):
    await svc.begin_login("fake")
    ctx.clock.advance(700)  # the first has expired, but the last clean-up was too recent
    await svc.begin_login("fake")
    assert svc.stats().pending_logins == 2
    ctx.clock.advance(400)
    await svc.begin_login("fake")
    assert svc.stats().pending_logins == 2  # the expired two were swept, the live one stays


# -- finishing a sign-in ------------------------------------------------------------------
@scenario()
async def test_a_finished_sign_in_creates_the_account_and_a_working_session(svc, ctx):
    start, result = await sign_in(svc, ctx)
    user = result.user
    assert user.id.startswith("u-") and user.kind is UserKind.MEMBER and user.provider == "fake"
    assert (user.name, user.email, user.expires_at) == ("Ada Lovelace", "ada@example.org", None)
    assert (result.session.user_id, result.max_age) == (user.id, 2_592_000)
    assert (
        result.redirect == "http://localhost:5173"
        and result.token
        and result.token != start.binding
    )
    principal = await svc.authenticate(result.token)
    assert (
        principal.user == user
        and principal.owner == user.id
        and principal.session.id == result.session.id
    )
    stats = svc.stats()
    assert (stats.users, stats.sessions, stats.pending_logins) == (1, 1, 0)
    assert result.to_dict() == {"user": user.to_dict(), "expires_at": result.session.expires_at}
    assert "subject" not in str(user.to_dict()) and "subject-1" not in str(user.to_dict())


@scenario()
async def test_where_the_browser_goes_afterwards_is_checked(svc, ctx):
    results = {}
    for label, target in (
        ("path", "/notebooks/3"),
        ("evil", "https://evil.example/x"),
        ("protocol-relative", "//evil.example"),
        ("none", None),
    ):
        results[label] = (await sign_in(svc, ctx, redirect=target))[1].redirect
    assert results == {
        "path": "http://localhost:5173/notebooks/3",
        "evil": "http://localhost:5173",
        "protocol-relative": "http://localhost:5173",
        "none": "http://localhost:5173",
    }


@scenario({"ARCHE_AUTH_ALLOWED_ORIGINS": "https://app.example.com"})
async def test_another_trusted_site_may_be_redirected_to(svc, ctx):
    _, result = await sign_in(svc, ctx, redirect="https://app.example.com/start?x=1")
    assert result.redirect == "https://app.example.com/start?x=1"


@scenario()
async def test_a_started_sign_in_can_be_finished_only_once(svc, ctx):
    start = await svc.begin_login("fake")
    state = ctx.provider.state
    await svc.complete_login("fake", code="c", state=state, binding=start.binding)
    with pytest.raises(LoginError, match="expired or was already used") as info:
        await svc.complete_login("fake", code="c", state=state, binding=start.binding)
    assert info.value.code == "invalid" and len(ctx.provider.calls) == 1


@scenario()
async def test_a_sign_in_must_come_back_to_the_browser_that_started_it(svc, ctx):
    start = await svc.begin_login("fake")
    state = ctx.provider.state
    for binding in ("", "someone-elses-cookie"):
        with pytest.raises(LoginError, match="not started in this browser") as info:
            await svc.complete_login("fake", code="c", state=state, binding=binding)
        assert info.value.code == "invalid"
        # the started sign-in is used up even by a wrong attempt, so it cannot be guessed at
        start = await svc.begin_login("fake")
        state = ctx.provider.state
    with pytest.raises(LoginError):
        await svc.complete_login(
            "fake", code="c", state=ctx.provider.authorized[0]["state"], binding=start.binding
        )
    assert ctx.provider.calls == [] and svc.stats().users == 0


@scenario()
async def test_a_missing_code_or_unknown_state_is_invalid(svc, ctx):
    start = await svc.begin_login("fake")
    with pytest.raises(LoginError) as no_code:
        await svc.complete_login("fake", code="", state=ctx.provider.state, binding=start.binding)
    assert no_code.value.code == "invalid"
    for state in ("", "never-issued", "x" * 5000):
        with pytest.raises(LoginError) as info:
            await svc.complete_login("fake", code="c", state=state, binding=start.binding)
        assert info.value.code == "invalid"
    assert svc.stats().users == 0


@scenario()
async def test_a_sign_in_that_took_too_long_is_invalid(svc, ctx):
    start = await svc.begin_login("fake")
    ctx.clock.advance(601)
    with pytest.raises(LoginError, match="expired"):
        await svc.complete_login("fake", code="c", state=ctx.provider.state, binding=start.binding)


FIRST, SECOND = FakeProvider(), other(provider_name="second")


@scenario(provider=FIRST, providers=providers_of(FIRST, SECOND))
async def test_a_sign_in_cannot_be_finished_through_a_different_provider(svc, ctx):
    start = await svc.begin_login("fake")
    with pytest.raises(LoginError) as info:
        await svc.complete_login(
            "second", code="c", state=ctx.provider.state, binding=start.binding
        )
    assert info.value.code == "invalid"


@scenario()
async def test_a_refusal_at_the_provider_is_denied_and_uses_up_the_sign_in(svc, ctx):
    start = await svc.begin_login("fake")
    state = ctx.provider.state
    with pytest.raises(LoginError, match="cancelled or refused") as info:
        await svc.complete_login(
            "fake", code="", state=state, binding=start.binding, error="access_denied"
        )
    assert info.value.code == "denied"
    with pytest.raises(LoginError) as again:
        await svc.complete_login("fake", code="c", state=state, binding=start.binding)
    assert again.value.code == "invalid" and svc.stats().pending_logins == 0


@scenario()
async def test_a_denial_without_a_known_state_is_still_a_denial(svc, ctx):
    with pytest.raises(LoginError) as info:
        await svc.complete_login("fake", code="", state="", binding="", error="access_denied")
    assert info.value.code == "denied"


@scenario(
    provider=FakeProvider(error=ProviderError("Fake did not accept the sign-in: invalid_grant"))
)
async def test_a_provider_that_will_not_say_who_the_person_is_fails_the_sign_in(svc, ctx):
    start = await svc.begin_login("fake")
    with pytest.raises(LoginError, match="invalid_grant") as info:
        await svc.complete_login("fake", code="c", state=ctx.provider.state, binding=start.binding)
    assert info.value.code == "provider" and svc.stats().users == 0 and svc.stats().sessions == 0


@scenario()
async def test_a_sign_in_needs_a_http_client(svc, ctx):
    svc.use_http(None)
    start = await svc.begin_login("fake")
    with pytest.raises(AuthUnavailableError, match="HTTP client"):
        await svc.complete_login("fake", code="c", state=ctx.provider.state, binding=start.binding)


# -- accounts -----------------------------------------------------------------------------
@scenario()
async def test_signing_in_again_finds_the_same_account_and_refreshes_what_the_provider_says(
    svc, ctx
):
    _, first = await sign_in(svc, ctx)
    ctx.clock.advance(60)
    ctx.provider.identity_value = ProviderIdentity(
        "subject-1", "Ada King", None, "https://img.example/a.png"
    )
    _, second = await sign_in(svc, ctx)
    assert second.user.id == first.user.id and svc.stats().users == 1 and svc.stats().sessions == 2
    assert (second.user.name, second.user.email, second.user.avatar_url) == (
        "Ada King",
        None,
        "https://img.example/a.png",
    )
    assert second.user.created_at == START and second.user.last_login_at == START + 60


@scenario()
async def test_different_people_and_different_providers_are_different_accounts(svc, ctx):
    _, ada = await sign_in(svc, ctx)
    grace = other()
    svc._factories["fake"] = lambda config: grace
    _, graces = await sign_in(svc, ctx, provider=grace)
    same_subject_elsewhere = other("subject-1", provider_name="second")
    svc._factories["second"] = lambda config: same_subject_elsewhere
    _, elsewhere = await sign_in(svc, ctx, provider=same_subject_elsewhere)
    assert len({ada.user.id, graces.user.id, elsewhere.user.id}) == 3 and svc.stats().users == 3


# -- sessions -----------------------------------------------------------------------------
@scenario()
async def test_a_value_that_is_not_a_session_is_nobody_and_never_an_error(svc, ctx):
    await sign_in(svc, ctx)
    for token in (None, "", "garbage", "x" * 257, "x" * 100_000, "é", " ", "null"):
        assert await svc.authenticate(token) is None


@scenario({"ARCHE_AUTH_SESSION_TTL": "1000"})
async def test_a_session_nobody_uses_ends_and_is_removed(svc, ctx):
    _, result = await sign_in(svc, ctx)
    ctx.clock.advance(999)
    assert await svc.authenticate(result.token) is not None
    ctx.clock.advance(1001)  # a full ttl since the last use: the use at 999 renewed it
    assert await svc.authenticate(result.token) is None
    assert svc.stats().sessions == 0


@scenario({"ARCHE_AUTH_SESSION_TTL": "1000", "ARCHE_AUTH_SESSION_TOUCH_INTERVAL": "100"})
async def test_a_session_in_use_is_renewed_but_not_on_every_request(svc, ctx):
    _, result = await sign_in(svc, ctx)
    ctx.clock.advance(50)
    quiet = await svc.authenticate(result.token)
    assert (quiet.session.last_seen_at, quiet.session.expires_at) == (
        START,
        START + 1000,
    )  # too soon
    ctx.clock.advance(100)  # now 150 seconds in
    renewed = await svc.authenticate(result.token)
    assert (renewed.session.last_seen_at, renewed.session.expires_at) == (START + 150, START + 1150)
    ctx.clock.advance(950)  # past the original expiry, inside the renewed one
    assert await svc.authenticate(result.token) is not None
    (listed,) = await svc.sessions(renewed)
    assert listed.expires_at == START + 2100


@scenario(
    {
        "ARCHE_AUTH_SESSION_TTL": "1000",
        "ARCHE_AUTH_SESSION_MAX_AGE": "1500",
        "ARCHE_AUTH_SESSION_TOUCH_INTERVAL": "0",
    }
)
async def test_however_often_it_is_used_a_session_ends_at_its_maximum_age(svc, ctx):
    _, result = await sign_in(svc, ctx)
    ctx.clock.advance(900)
    assert (
        await svc.authenticate(result.token)
    ).session.expires_at == START + 1500  # capped, not 1900
    ctx.clock.advance(500)  # 1400 seconds in
    assert await svc.authenticate(result.token) is not None
    ctx.clock.advance(101)  # 1501
    assert await svc.authenticate(result.token) is None


@scenario({"ARCHE_AUTH_MAX_SESSIONS": "2"})
async def test_an_account_keeps_only_its_newest_sessions(svc, ctx):
    tokens = []
    for _ in range(3):
        tokens.append((await sign_in(svc, ctx))[1].token)
        ctx.clock.advance(1)
    alive = [await svc.authenticate(token) is not None for token in tokens]
    assert alive == [False, True, True] and svc.stats().sessions == 2


@scenario()
async def test_a_browsers_name_is_kept_short_and_printable(svc, ctx):
    _, result = await sign_in(svc, ctx, agent="Fire\x00fox\n" + "x" * 300)
    assert result.session.agent.startswith("Firefox") and len(result.session.agent) == 200
    assert result.session.agent.isprintable()


@scenario()
async def test_signing_out_ends_that_session_only(svc, ctx):
    _, first = await sign_in(svc, ctx)
    _, second = await sign_in(svc, ctx)
    await svc.logout(await svc.authenticate(first.token))
    assert (
        await svc.authenticate(first.token) is None
        and await svc.authenticate(second.token) is not None
    )
    still_in = await svc.authenticate(second.token)
    await svc.logout(Principal(still_in.user))  # a principal with no session: nothing to end
    assert await svc.authenticate(second.token) is not None


@scenario()
async def test_sessions_are_listed_newest_first_and_can_be_ended_one_by_one(svc, ctx):
    _, first = await sign_in(svc, ctx, agent="Laptop")
    ctx.clock.advance(5)
    _, second = await sign_in(svc, ctx, agent="Phone")
    me = await svc.authenticate(second.token)
    assert [s.agent for s in await svc.sessions(me)] == ["Phone", "Laptop"]
    await svc.revoke_session(me, first.session.id)
    assert (
        await svc.authenticate(first.token) is None
        and await svc.authenticate(second.token) is not None
    )
    with pytest.raises(AuthSessionNotFoundError, match="no signed-in session"):
        await svc.revoke_session(me, first.session.id)


@scenario()
async def test_nobody_can_end_or_see_another_accounts_sessions(svc, ctx):
    _, ada = await sign_in(svc, ctx)
    grace_provider = other()
    svc._factories["fake"] = lambda config: grace_provider
    _, grace = await sign_in(svc, ctx, provider=grace_provider)
    ada_p, grace_p = await svc.authenticate(ada.token), await svc.authenticate(grace.token)
    with pytest.raises(AuthSessionNotFoundError):
        await svc.revoke_session(grace_p, ada.session.id)
    assert await svc.authenticate(ada.token) is not None
    assert [s.id for s in await svc.sessions(grace_p)] == [grace.session.id]
    assert [s.id for s in await svc.sessions(ada_p)] == [ada.session.id]


# -- demo accounts ------------------------------------------------------------------------
@scenario()
async def test_a_demo_account_is_a_real_isolated_account_that_ends(svc, ctx):
    result = await svc.demo_login(agent="Safari")
    user = result.user
    assert (
        user.kind is UserKind.DEMO and user.provider == "demo" and user.name == "Demo contributor"
    )
    assert user.id.startswith("demo-") and user.id != BUILTIN_OWNER and user.email is None
    assert user.expires_at == START + DAY and result.session.expires_at == START + DAY
    assert (result.max_age, result.redirect) == (86_400, "http://localhost:5173")
    principal = await svc.authenticate(result.token)
    assert principal.owner == user.id and svc.stats().demo_users == 1
    other_visitor = await svc.demo_login()
    assert other_visitor.user.id != user.id  # nobody shares a demo account


@scenario()
async def test_a_demo_session_is_not_extended_by_using_it_and_ends_with_the_account(svc, ctx):
    result = await svc.demo_login()
    ctx.clock.advance(3600)
    used = await svc.authenticate(result.token)
    assert used.session.expires_at == START + DAY and used.session.last_seen_at == START
    ctx.clock.advance(DAY)
    assert await svc.authenticate(result.token) is None


@scenario({"ARCHE_AUTH_DEMO_ENABLED": "false"})
async def test_demo_accounts_can_be_switched_off(svc, ctx):
    with pytest.raises(DemoDisabledError, match="switched off"):
        await svc.demo_login()
    assert svc.stats().users == 0


@scenario({"ARCHE_AUTH_DEMO_MAX_ACCOUNTS": "2"})
async def test_only_so_many_demo_accounts_exist_and_expired_ones_make_room(svc, ctx):
    await svc.demo_login()
    await svc.demo_login()
    with pytest.raises(DemoLimitError, match="too many demo accounts"):
        await svc.demo_login()
    assert issubclass(DemoLimitError, AuthBusyError)
    ctx.clock.advance(DAY + 1)
    await svc.demo_login()
    assert svc.stats().demo_users == 1


@scenario()
async def test_a_real_sign_in_is_not_counted_against_the_demo_limit(svc, ctx):
    ctx.settings.set("auth_demo_max_accounts", 1)
    await sign_in(svc, ctx)
    await svc.demo_login()
    with pytest.raises(DemoLimitError):
        await svc.demo_login()


@scenario()
async def test_demo_accounts_can_be_switched_off_while_running(svc, ctx):
    await svc.demo_login()
    ctx.settings.set("auth_demo_enabled", False)
    with pytest.raises(DemoDisabledError):
        await svc.demo_login()
    ctx.settings.set("auth_demo_enabled", True)
    await svc.demo_login()


# -- tidying up ---------------------------------------------------------------------------
@scenario()
async def test_an_expired_demo_account_goes_with_everything_in_it(svc, ctx):
    result = await svc.demo_login()
    owner = result.user.id
    await ctx.notebooks.create(owner, title="mine", cells=[CellDraft()])
    ctx.terminal.open(owner)
    keeper = await svc.demo_login()
    ctx.clock.advance(DAY - 10)
    await svc.authenticate(keeper.token)  # no effect on its end
    ctx.clock.advance(11)
    report = await svc.purge()
    assert (report.sessions, report.accounts) == (2, 2)
    assert (await ctx.notebooks.list(owner)).total == 0 and ctx.terminal.sessions(owner) == ()
    assert svc.stats().users == 0 and svc.stats().sessions == 0


@scenario()
async def test_what_has_not_expired_is_left_alone(svc, ctx):
    demo = await svc.demo_login()
    _, member = await sign_in(svc, ctx)
    await svc.begin_login("fake")
    ctx.clock.advance(3600)
    report = await svc.purge()
    assert (report.sessions, report.logins, report.accounts) == (0, 1, 0)
    assert (
        await svc.authenticate(demo.token) is not None
        and await svc.authenticate(member.token) is not None
    )


class Flaky:
    name = "flaky"

    def __init__(self):
        self.broken, self.erased = True, []

    async def erase_owner(self, owner):
        if self.broken:
            raise RuntimeError("disk on fire")
        self.erased.append(owner)
        return 1


@scenario(erasers=[Flaky()])
async def test_a_demo_account_whose_data_cannot_be_erased_is_kept_for_the_next_clean_up(svc, ctx):
    eraser = ctx.api.service._erasers["flaky"]
    result = await svc.demo_login()
    ctx.clock.advance(DAY + 1)
    assert (await svc.purge()).accounts == 0 and svc.stats().users == 1
    eraser.broken = False
    assert (
        (await svc.purge()).accounts == 1
        and eraser.erased == [result.user.id]
        and svc.stats().users == 0
    )


@scenario()
async def test_expired_sessions_and_started_sign_ins_are_swept_with_their_counts(svc, ctx):
    ctx.settings.set("auth_session_ttl", 100)
    await sign_in(svc, ctx)
    await svc.begin_login("fake")
    ctx.clock.advance(700)
    report = await svc.purge()
    assert (report.sessions, report.logins, report.accounts) == (1, 1, 0)
    assert await svc.purge() == type(report)(0, 0, 0)


# -- deleting an account ------------------------------------------------------------------
@scenario()
async def test_deleting_an_account_erases_its_notebooks_and_terminals_then_the_account(svc, ctx):
    _, result = await sign_in(svc, ctx)
    owner = result.user.id
    await ctx.notebooks.create(owner, title="one", cells=[CellDraft()])
    await ctx.notebooks.create(owner, title="two")
    ctx.terminal.open(owner)
    await ctx.notebooks.create("someone-else", title="not mine")
    removal = await svc.delete_account(await svc.authenticate(result.token))
    assert removal.user_id == owner and dict(removal.erased) == {"notebooks": 2, "terminal": 1}
    assert removal.to_dict() == {"erased": {"notebooks": 2, "terminal": 1}}
    assert await svc.authenticate(result.token) is None and svc.stats().users == 0
    assert (await ctx.notebooks.list(owner)).total == 0 and (
        await ctx.notebooks.list("someone-else")
    ).total == 1


@scenario(erasers=[Flaky()])
async def test_if_some_data_cannot_be_erased_the_account_stays_so_the_person_can_try_again(
    svc, ctx
):
    _, result = await sign_in(svc, ctx)
    principal = await svc.authenticate(result.token)
    with pytest.raises(AuthUnavailableError, match="account was kept"):
        await svc.delete_account(principal)
    assert await svc.authenticate(result.token) is not None and svc.stats().users == 1
    ctx.api.service._erasers["flaky"].broken = False
    await svc.delete_account(principal)
    assert await svc.authenticate(result.token) is None


@scenario(notebooks=False, terminal=False)
async def test_without_the_other_modules_there_is_nothing_else_to_erase(svc, ctx):
    _, result = await sign_in(svc, ctx)
    removal = await svc.delete_account(await svc.authenticate(result.token))
    assert dict(removal.erased) == {} and svc.stats().users == 0


@scenario({"ARCHE_AUTH_MODE": "open"})
async def test_the_built_in_local_user_has_no_account_to_delete(svc, ctx):
    principal = await svc.resolve(None)
    with pytest.raises(NotAuthenticatedError, match="no account"):
        await svc.delete_account(principal)
    assert await svc.sessions(principal) == ()
    await svc.logout(principal)  # nothing to end, and no error


# -- who is asking: required and open mode ------------------------------------------------
@scenario()
async def test_in_required_mode_nobody_is_nobody(svc, ctx):
    for token in (None, "", "garbage"):
        with pytest.raises(NotAuthenticatedError, match="sign in"):
            await svc.resolve(token)
    _, result = await sign_in(svc, ctx)
    assert (await svc.resolve(result.token)).owner == result.user.id


@scenario({"ARCHE_AUTH_MODE": "open"})
async def test_in_open_mode_nobody_is_the_built_in_owner_but_a_signed_in_person_is_themselves(
    svc, ctx
):
    anonymous = await svc.resolve(None)
    assert anonymous.owner == BUILTIN_OWNER == "demo" and anonymous.session is None
    assert (
        anonymous.user.kind is UserKind.BUILTIN and (await svc.resolve("garbage")).owner == "demo"
    )
    _, result = await sign_in(svc, ctx)
    assert (await svc.resolve(result.token)).owner == result.user.id != "demo"


@scenario()
async def test_the_mode_can_be_changed_while_running(svc, ctx):
    with pytest.raises(NotAuthenticatedError):
        await svc.resolve(None)
    ctx.settings.set("auth_mode", "open")
    assert (await svc.resolve(None)).owner == "demo" and svc.mode == "open"
    ctx.settings.set("auth_mode", "required")
    with pytest.raises(NotAuthenticatedError):
        await svc.resolve(None)


# -- browser safety -----------------------------------------------------------------------
@scenario({"ARCHE_AUTH_ALLOWED_ORIGINS": "https://app.example.com"})
async def test_a_browser_request_that_changes_something_must_come_from_a_trusted_site(svc, ctx):
    trusted = (
        "http://localhost:5173",
        "http://localhost:8000",
        "http://127.0.0.1:5173",
        "http://127.0.0.1:8000",
        "https://app.example.com",
    )
    for method in ("POST", "PATCH", "DELETE", "PUT", "post"):
        for origin in trusted:
            svc.check_origin(method, origin)
        for origin in (
            "https://evil.example",
            "null",
            "http://localhost:5174",
            "http://localhost",
            "https://app.example.com.evil.example",
            "",
        ):
            with pytest.raises(OriginNotAllowedError, match="not allowed"):
                svc.check_origin(method, origin)


@scenario()
async def test_reads_and_requests_with_no_origin_are_not_browser_attacks(svc, ctx):
    for method in ("GET", "HEAD", "OPTIONS", "get"):
        svc.check_origin(method, "https://evil.example")
    for method in ("POST", "DELETE"):
        svc.check_origin(method, None)  # curl, another server


@scenario()
async def test_the_trusted_sites_follow_the_settings(svc, ctx):
    with pytest.raises(OriginNotAllowedError):
        svc.check_origin("POST", "https://studio.example.com")
    ctx.settings.set("auth_frontend_url", "https://studio.example.com")
    svc.check_origin("POST", "https://studio.example.com")
    assert "https://studio.example.com" in svc.origins()


# -- cookies and status -------------------------------------------------------------------
@scenario()
async def test_the_session_cookie_is_http_only_and_lax_and_the_sign_in_cookie_is_scoped(svc, ctx):
    session = svc.session_cookie("secret", 1000)
    assert (session.name, session.value, session.max_age, session.path) == (
        "nixstudio_session",
        "secret",
        1000,
        "/",
    )
    assert (session.httponly, session.samesite, session.secure) == (True, "lax", False)
    binding = svc.binding_cookie("bind")
    assert (binding.name, binding.path, binding.max_age, binding.samesite) == (
        "nixstudio_session_login",
        "/api/auth",
        600,
        "lax",
    )
    gone = svc.clear_session_cookie()
    assert (gone.value, gone.max_age, gone.name) == ("", 0, "nixstudio_session")
    assert (
        svc.clear_binding_cookie().path == "/api/auth" and svc.binding_cookie_name == binding.name
    )


@scenario(
    {
        "ARCHE_AUTH_PUBLIC_URL": "https://api.example.com",
        "ARCHE_AUTH_COOKIE_SAMESITE": "none",
        "ARCHE_AUTH_COOKIE_NAME": "sid",
    }
)
async def test_cookies_for_another_site_are_secure_and_the_name_is_configurable(svc, ctx):
    session = svc.session_cookie("s", 5)
    assert (session.name, session.secure, session.samesite) == ("sid", True, "none")
    assert svc.binding_cookie("b").secure is True and svc.binding_cookie("b").samesite == "lax"
    assert svc.cookie_name == "sid"


@scenario()
async def test_the_status_lists_the_ways_to_sign_in(svc, ctx):
    status = svc.status()
    assert status.mode == "required" and status.demo_enabled and status.demo_ttl == DAY
    assert [(p.id, p.label, p.login_url) for p in status.providers] == [
        ("fake", "Fake", "http://localhost:8000/api/auth/login/fake")
    ]
    assert (
        status.to_dict()["demo"] == {"enabled": True, "ttl": DAY, "needs_password": False}
        and status.secure_cookies is False
    )


@scenario(
    providers={"off": lambda config: None, "on": lambda config: FakeProvider(name="on", label="On")}
)
async def test_a_provider_that_is_not_configured_is_not_offered(svc, ctx):
    assert [p.id for p in svc.providers()] == ["on"]
    with pytest.raises(UnknownProviderError):
        await svc.begin_login("off")


@scenario()
async def test_where_a_failed_sign_in_sends_the_browser(svc, ctx):
    assert svc.failure_redirect("denied") == "http://localhost:5173?auth_error=denied"
    ctx.settings.set("auth_frontend_url", "https://studio.example.com/app")
    assert svc.failure_redirect("invalid") == "https://studio.example.com/app?auth_error=invalid"
    assert svc.safe_redirect("/x") == "https://studio.example.com/x"


@scenario()
async def test_without_a_database_nothing_can_be_done_and_the_error_says_so(svc, ctx):
    from nixstudio.auth import AuthApi

    bare = AuthApi(providers=providers_of(FakeProvider())).service
    with pytest.raises(AuthUnavailableError, match="database is not connected"):
        await bare.begin_login("fake")
    with pytest.raises(AuthUnavailableError):
        bare.stats()
    assert await bare.authenticate(None) is None  # no token: no need to ask the database


@scenario(clock=Clock(START + 5))
async def test_the_clock_is_the_one_the_service_was_given(svc, ctx):
    result = await svc.demo_login()
    assert result.user.created_at == START + 5
