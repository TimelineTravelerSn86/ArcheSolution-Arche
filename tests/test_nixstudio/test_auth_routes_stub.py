"""The auth routes, the guard dependencies and the app's composition, run against stand-ins
for FastAPI and pydantic (the real FastAPI is exercised by test_app_fastapi_auth.py)."""

import asyncio
import inspect
from types import SimpleNamespace

import pytest
from auth_fakes import Clock, FakeProvider, providers_of
from fastapi_stubs import stubbed

from arche.limits import LimitsProtocol
from arche.settings import EnvSource, SettingsApi
from nixstudio.auth import (
    CALLBACK_PATH,
    LOGIN_PATH,
    SCOPES,
    AuthApi,
    AuthProtocol,
    AuthSessionNotFoundError,
    AuthTokenNotFoundError,
    DemoPasswordError,
    InsufficientScopeError,
    NotAuthenticatedError,
    OriginNotAllowedError,
    TokenNotAllowedError,
    UnknownProviderError,
)
from nixstudio.notebooks import CellDraft, NotebooksProtocol
from nixstudio.terminal import TerminalProtocol

UA = "Mozilla/5.0 (test)"
FRONT = "http://localhost:5173"


def engine_for(api, env=None, provider=None):
    environ = {
        "ARCHE_LOG_CONSOLE": "false",
        "ARCHE_DB_PATH": ":memory:",
        "ARCHE_RUNNER_MODE": "simulated",
        **(env or {}),
    }
    auth = AuthApi(providers=providers_of(provider or FakeProvider()), clock=Clock())
    return api.app.build_engine(SettingsApi(sources=[EnvSource(environ=environ)]), auth=auth)


def served(env=None):
    """Run ``body(api, auth, ctx, call)`` with the routes imported against stand-ins."""

    def decorate(body):
        def test():
            with stubbed() as api:
                provider = FakeProvider()
                engine = engine_for(api, env, provider)

                async def main():
                    async with engine:
                        auth = engine.get(AuthProtocol)
                        ctx = type(
                            "Ctx",
                            (),
                            {
                                "provider": provider,
                                "engine": engine,
                                "notebooks": engine.get(NotebooksProtocol),
                                "terminal": engine.get(TerminalProtocol),
                            },
                        )()

                        async def call(method, path, **arguments):
                            function, _ = api.auth_routes.router.routes[(method, path)]
                            wanted = inspect.signature(function).parameters
                            given = {
                                "auth": auth,
                                "limits": engine.get(LimitsProtocol),
                                "request": api.auth_routes.Request(),
                                "response": api.auth_routes.Response(),
                                **arguments,
                            }
                            return await function(**{k: v for k, v in given.items() if k in wanted})

                        return await body(api, auth, ctx, call)

                return asyncio.run(main())

        test.__name__, test.__doc__ = body.__name__, body.__doc__
        return test

    return decorate


async def start(api, auth, ctx, call, redirect=None):
    response = await call("GET", "/auth/login/{provider}", provider="fake", redirect=redirect)
    return response, response.cookies[auth.binding_cookie_name]["value"]


async def finish(api, auth, ctx, call, binding, **overrides):
    values = {"code": "the-code", "state": ctx.provider.state, "error": None, **overrides}
    request = api.auth_routes.Request(
        cookies={auth.binding_cookie_name: binding}, headers={"user-agent": UA}
    )
    return await call(
        "GET", "/auth/callback/{provider}", provider="fake", request=request, **values
    )


async def signed_in(api, auth, ctx, call):
    _, binding = await start(api, auth, ctx, call)
    done = await finish(api, auth, ctx, call, binding)
    return done.cookies[auth.cookie_name]["value"]


# -- the route table ----------------------------------------------------------------------
@served()
async def test_the_route_table_is_exactly_this(api, auth, ctx, call):
    table = {
        key: options.get("status_code", 200)
        for key, (_, options) in api.auth_routes.router.routes.items()
    }
    assert table == {
        ("GET", "/auth/providers"): 200,
        ("GET", "/auth/login/{provider}"): 302,
        ("GET", "/auth/callback/{provider}"): 303,
        ("POST", "/auth/demo"): 201,
        ("GET", "/auth/me"): 200,
        ("POST", "/auth/logout"): 204,
        ("GET", "/auth/sessions"): 200,
        ("DELETE", "/auth/sessions/{session_id}"): 204,
        ("DELETE", "/auth/me"): 200,
        ("POST", "/auth/tokens"): 201,
        ("GET", "/auth/tokens"): 200,
        ("DELETE", "/auth/tokens/{token_id}"): 204,
    }
    assert all(options.get("summary") for _, options in api.auth_routes.router.routes.values())


@served()
async def test_the_whole_auth_router_refuses_browser_requests_from_other_sites(
    api, auth, ctx, call
):
    assert api.auth_routes.router.options["dependencies"] == [api.deps.same_origin]
    assert api.deps.same_origin.dependency is api.deps.origin_guard


@served()
async def test_the_paths_providers_are_told_about_match_where_the_routes_really_are(
    api, auth, ctx, call
):
    assert CALLBACK_PATH == api.app.API_PREFIX + "/auth/callback"
    assert LOGIN_PATH == api.app.API_PREFIX + "/auth/login"
    assert ("GET", "/auth/callback/{provider}") in api.auth_routes.router.routes
    assert auth.status().providers[0].login_url == "http://localhost:8000" + LOGIN_PATH + "/fake"


# -- how to sign in -----------------------------------------------------------------------
@served()
async def test_the_provider_list_says_how_to_sign_in(api, auth, ctx, call):
    assert await call("GET", "/auth/providers") == {
        "mode": "required",
        "providers": [
            {
                "id": "fake",
                "label": "Fake",
                "login_url": "http://localhost:8000/api/auth/login/fake",
            }
        ],
        "demo": {"enabled": True, "ttl": 86400.0, "needs_password": False},
    }


@served()
async def test_starting_redirects_to_the_provider_and_keeps_a_secret_in_a_scoped_cookie(
    api, auth, ctx, call
):
    response, binding = await start(api, auth, ctx, call)
    assert response.status_code == 302 and response.headers["Location"].startswith(
        "https://idp.example/authorize"
    )
    assert response.headers["Cache-Control"] == "no-store"
    cookie = response.cookies[auth.binding_cookie_name]
    assert (
        cookie["value"] == binding and cookie["path"] == "/api/auth" and cookie["httponly"] is True
    )
    assert (cookie["samesite"], cookie["secure"], cookie["max_age"]) == ("lax", False, 600)
    assert auth.cookie_name not in response.cookies  # nobody is signed in yet


@served()
async def test_an_unknown_provider_is_a_not_found_error(api, auth, ctx, call):
    with pytest.raises(UnknownProviderError):
        await call("GET", "/auth/login/{provider}", provider="myspace", redirect=None)
    with pytest.raises(UnknownProviderError):
        await call(
            "GET", "/auth/callback/{provider}", provider="myspace", code="c", state="s", error=None
        )


@served()
async def test_finishing_opens_the_session_and_sends_the_browser_to_the_front_end(
    api, auth, ctx, call
):
    start_response, binding = await start(api, auth, ctx, call, redirect="/notebooks/3")
    done = await finish(api, auth, ctx, call, binding)
    assert done.status_code == 303 and done.headers["Location"] == FRONT + "/notebooks/3"
    assert done.headers["Cache-Control"] == "no-store"
    cookie = done.cookies[auth.cookie_name]
    assert (cookie["path"], cookie["httponly"], cookie["samesite"], cookie["secure"]) == (
        "/",
        True,
        "lax",
        False,
    )
    assert cookie["max_age"] == 2_592_000 and cookie["value"] != binding
    assert [c["key"] for c in done.deleted_cookies] == [auth.binding_cookie_name]
    assert (
        done.deleted_cookies[0]["path"] == "/api/auth"
    )  # the sign-in cookie is cleared, same scope
    principal = await auth.authenticate(cookie["value"])
    assert principal.user.name == "Ada Lovelace" and principal.session.agent == UA


@served()
async def test_a_failed_sign_in_goes_back_to_the_front_end_with_a_reason_not_a_json_error(
    api, auth, ctx, call
):
    _, binding = await start(api, auth, ctx, call)
    cases = [
        ({"state": "never-issued"}, "invalid"),
        ({"code": ""}, "invalid"),
        ({"error": "access_denied", "code": ""}, "denied"),
    ]
    for overrides, reason in cases:
        _, binding = await start(api, auth, ctx, call)
        failed = await finish(api, auth, ctx, call, binding, **overrides)
        assert (
            failed.status_code == 303
            and failed.headers["Location"] == f"{FRONT}?auth_error={reason}"
        )
        assert auth.cookie_name not in failed.cookies  # no session
        assert [c["key"] for c in failed.deleted_cookies] == [auth.binding_cookie_name]
    assert auth.stats().users == 0


@served()
async def test_a_sign_in_without_the_browsers_cookie_is_refused(api, auth, ctx, call):
    await start(api, auth, ctx, call)
    failed = await finish(api, auth, ctx, call, binding="")
    assert failed.headers["Location"] == f"{FRONT}?auth_error=invalid" and auth.stats().users == 0


@served()
async def test_a_provider_that_fails_sends_the_browser_back_with_provider(api, auth, ctx, call):
    from nixstudio.auth import ProviderError

    ctx.provider.error = ProviderError("Fake did not accept the sign-in")
    _, binding = await start(api, auth, ctx, call)
    failed = await finish(api, auth, ctx, call, binding)
    assert failed.headers["Location"] == f"{FRONT}?auth_error=provider"


# -- demo ---------------------------------------------------------------------------------
@served()
async def test_a_demo_account_comes_with_its_cookie(api, auth, ctx, call):
    response = api.auth_routes.Response()
    request = api.auth_routes.Request(headers={"user-agent": UA})
    body = await call("POST", "/auth/demo", request=request, response=response)
    assert set(body) == {"user", "expires_at"} and body["user"]["kind"] == "demo"
    assert body["user"]["id"].startswith("demo-") and "subject" not in body["user"]
    cookie = response.cookies[auth.cookie_name]
    assert cookie["max_age"] == 86_400 and cookie["httponly"] is True
    assert response.headers["Cache-Control"] == "no-store"
    assert (await auth.authenticate(cookie["value"])).session.agent == UA


# -- the signed-in person -----------------------------------------------------------------
@served()
async def test_me_says_who_is_signed_in_and_which_session_is_this_one(api, auth, ctx, call):
    token = await signed_in(api, auth, ctx, call)
    principal = await auth.resolve(token)
    response = api.auth_routes.Response()
    body = await call("GET", "/auth/me", principal=principal, response=response)
    assert body["mode"] == "required" and body["user"]["name"] == "Ada Lovelace"
    assert body["session"]["current"] is True and body["session"]["id"] == principal.session.id
    assert response.headers["Cache-Control"] == "no-store"


@served({"ARCHE_AUTH_MODE": "open"})
async def test_in_open_mode_me_is_the_built_in_user_with_no_session(api, auth, ctx, call):
    body = await call(
        "GET", "/auth/me", principal=await auth.resolve(None), response=api.auth_routes.Response()
    )
    assert body["mode"] == "open" and body["session"] is None
    assert (body["user"]["id"], body["user"]["kind"]) == ("demo", "builtin")


@served()
async def test_signing_out_ends_the_session_and_clears_the_cookie(api, auth, ctx, call):
    token = await signed_in(api, auth, ctx, call)
    request = api.auth_routes.Request(cookies={auth.cookie_name: token})
    response = await call("POST", "/auth/logout", request=request)
    assert response.status_code == 204 and [c["key"] for c in response.deleted_cookies] == [
        auth.cookie_name
    ]
    assert response.deleted_cookies[0]["path"] == "/" and await auth.authenticate(token) is None


@served()
async def test_signing_out_with_nothing_to_end_still_succeeds_and_clears_the_cookie(
    api, auth, ctx, call
):
    for cookies in ({}, {"nixstudio_session": "garbage"}):
        response = await call(
            "POST", "/auth/logout", request=api.auth_routes.Request(cookies=cookies)
        )
        assert response.status_code == 204 and len(response.deleted_cookies) == 1


@served()
async def test_the_sessions_are_listed_with_the_current_one_marked_and_can_be_ended(
    api, auth, ctx, call
):
    first = await signed_in(api, auth, ctx, call)
    second = await signed_in(api, auth, ctx, call)
    me = await auth.resolve(second)
    listing = await call("GET", "/auth/sessions", principal=me)
    assert sorted(s["current"] for s in listing) == [False, True]
    assert [s["id"] for s in listing if s["current"]] == [me.session.id]
    other = next(s["id"] for s in listing if not s["current"])
    ended = await call("DELETE", "/auth/sessions/{session_id}", session_id=other, principal=me)
    assert ended.status_code == 204 and ended.deleted_cookies == []  # not my own: the cookie stays
    assert await auth.authenticate(first) is None and await auth.authenticate(second) is not None
    with pytest.raises(AuthSessionNotFoundError):
        await call("DELETE", "/auth/sessions/{session_id}", session_id=other, principal=me)
    mine = await call(
        "DELETE", "/auth/sessions/{session_id}", session_id=me.session.id, principal=me
    )
    assert [c["key"] for c in mine.deleted_cookies] == [auth.cookie_name]  # ending my own clears it


@served()
async def test_deleting_the_account_erases_the_data_and_clears_the_cookie(api, auth, ctx, call):
    token = await signed_in(api, auth, ctx, call)
    me = await auth.resolve(token)
    await ctx.notebooks.create(me.owner, title="mine", cells=[CellDraft()])
    ctx.terminal.open(me.owner)
    response = api.auth_routes.Response()
    body = await call("DELETE", "/auth/me", principal=me, response=response)
    assert body == {"erased": {"notebooks": 1, "terminal": 1, "workspace": 0}}
    assert [c["key"] for c in response.deleted_cookies] == [auth.cookie_name]
    assert (
        await auth.authenticate(token) is None and (await ctx.notebooks.list(me.owner)).total == 0
    )


# -- the guard dependencies ---------------------------------------------------------------
@served()
async def test_the_guard_finds_the_session_in_the_cookie(api, auth, ctx, call):
    token = await signed_in(api, auth, ctx, call)
    request = api.deps.Request(cookies={auth.cookie_name: token}, method="GET")
    principal = await api.deps.current_principal(request, auth)
    assert (
        principal.user.name == "Ada Lovelace"
        and await api.deps.current_owner(principal) == principal.user.id
    )


@served()
async def test_the_guard_refuses_a_request_with_no_session_in_required_mode(api, auth, ctx, call):
    for cookies in ({}, {auth.cookie_name: "garbage"}, {"other": "cookie"}):
        with pytest.raises(NotAuthenticatedError):
            await api.deps.current_principal(api.deps.Request(cookies=cookies), auth)


@served({"ARCHE_AUTH_MODE": "open"})
async def test_in_open_mode_the_guard_lets_anyone_in_as_the_built_in_owner(api, auth, ctx, call):
    principal = await api.deps.current_principal(api.deps.Request(), auth)
    assert await api.deps.current_owner(principal) == "demo" == api.deps.DEMO_OWNER


@served({"ARCHE_AUTH_MODE": "open"})
async def test_a_browser_request_from_another_site_is_refused_even_in_open_mode(
    api, auth, ctx, call
):
    for guard in (api.deps.current_principal, api.deps.origin_guard):
        evil = api.deps.Request(headers={"origin": "https://evil.example"}, method="POST")
        with pytest.raises(OriginNotAllowedError):
            await guard(evil, auth)
        for ok in (
            api.deps.Request(headers={"origin": FRONT}, method="POST"),
            api.deps.Request(headers={}, method="DELETE"),
            api.deps.Request(headers={"origin": "https://evil.example"}, method="GET"),
        ):
            await guard(ok, auth)


@served()
async def test_the_user_agent_is_read_from_the_request(api, auth, ctx, call):
    assert api.deps.user_agent(api.deps.Request(headers={"user-agent": UA})) == UA
    assert api.deps.user_agent(api.deps.Request()) == ""
    assert api.deps.authenticated.dependency is api.deps.current_principal


# -- how the app is put together ----------------------------------------------------------
def test_everything_except_sign_in_is_behind_the_guard():
    with stubbed() as api:
        app = api.app.create_app(engine_for(api))
        routers = [router for router, _ in app.routers][1:]  # the first is the health router
        guards = app.router_dependencies[1:]
        assert (
            routers[0] is api.auth_routes.router and guards[0] is None
        )  # a person has no session yet
        protected = routers[1:-1]  # the workspace guards itself
        assert guards[-1] is None
        assert len(protected) == 6 and len({id(router) for router in protected}) == 6
        assert api.auth_routes.router not in protected
        assert all(dep == [api.deps.authenticated] for dep in guards[1:-1])
        assert [prefix for _, prefix in app.routers][1:] == ["/api"] * 8


def test_the_browser_app_may_call_the_api_with_its_cookie():
    with stubbed() as api:
        app = api.app.create_app(
            engine_for(api, {"ARCHE_AUTH_ALLOWED_ORIGINS": "https://app.example.com"})
        )
        (cors_class, options) = next(
            (c, o) for c, o in app.middleware if c.__name__ == "CORSMiddleware"
        )
        assert options["allow_origins"] == [
            "http://localhost:5173",
            "http://localhost:8000",
            "https://app.example.com",
            "http://127.0.0.1:5173",
            "http://127.0.0.1:8000",
        ]
        assert options["allow_credentials"] is True and "*" not in options["allow_origins"]
        assert options["allow_headers"] == ["*"] and "PATCH" in options["allow_methods"]
        exposed = {name.lower() for name in options["expose_headers"]}
        assert {
            "x-request-id",
            "x-current-revision",
            "retry-after",
            "content-disposition",
        } <= exposed
        assert cors_class is api.cors.CORSMiddleware


def test_without_the_auth_module_there_are_no_cors_rules():
    from arche.engine.presets import standard

    with stubbed() as api:
        engine = standard(
            settings=SettingsApi(sources=[EnvSource(environ={"ARCHE_LOG_CONSOLE": "false"})])
        )
        app = api.app.create_app(engine)
        assert [c.__name__ for c, _ in app.middleware] == ["RequestContextMiddleware"]


def test_the_default_engine_includes_auth_after_everything_it_erases():
    with stubbed() as api:
        engine = api.app.build_engine(SettingsApi(sources=[EnvSource(environ={})]))
        order = engine.wire().order
        assert order[-1] == "nixstudio.auth" and order.index("nixstudio.terminal") < order.index(
            "nixstudio.auth"
        )


# -- API tokens ---------------------------------------------------------------------------
def bearer(api, secret, method="GET", route_extra=None, **extra):
    """A request the way a script sends it: a bearer secret, no cookie."""
    route = SimpleNamespace(openapi_extra=route_extra)
    return api.deps.Request(
        headers={"authorization": f"Bearer {secret}", **extra},
        method=method,
        scope={"route": route},
    )


async def make_token(api, auth, call, session, scopes, name="ci", **more):
    me = await auth.authenticate(session)
    body = api.schemas.TokenIn(name=name, scopes=scopes, **more)
    created = await call("POST", "/auth/tokens", body=body, principal=me)
    return me, created


@served()
async def test_a_member_makes_lists_and_revokes_tokens_through_the_routes(api, auth, ctx, call):
    session = await signed_in(api, auth, ctx, call)
    response = api.auth_routes.Response()
    me = await auth.authenticate(session)
    body = api.schemas.TokenIn(name="  CI  ", scopes=["run", "read"], ttl_days=30)
    created = await call("POST", "/auth/tokens", body=body, principal=me, response=response)
    assert created["token"].startswith("nxs_") and created["scopes"] == ["read", "run"]
    assert created["name"] == "CI" and created["last_used_at"] is None
    assert response.headers["Cache-Control"] == "no-store"  # a secret must never be cached

    listed = await call("GET", "/auth/tokens", principal=me)
    assert [t["id"] for t in listed] == [created["id"]] and "token" not in listed[0]

    assert (
        await call("DELETE", "/auth/tokens/{token_id}", token_id=created["id"], principal=me)
    ).status_code == 204
    assert await call("GET", "/auth/tokens", principal=me) == []
    with pytest.raises(AuthTokenNotFoundError):
        await call("DELETE", "/auth/tokens/{token_id}", token_id=created["id"], principal=me)


@served()
async def test_a_token_works_as_a_bearer_within_its_scopes_and_is_the_same_owner(
    api, auth, ctx, call
):
    session = await signed_in(api, auth, ctx, call)
    me, created = await make_token(api, auth, call, session, ["read", "write"])
    principal = await api.deps.current_principal(bearer(api, created["token"]), auth)
    assert principal.owner == me.owner and principal.session is None
    assert principal.token.id == created["id"]
    await api.deps.current_principal(bearer(api, created["token"], method="POST"), auth)
    shown = await call("GET", "/auth/me", principal=principal)
    assert shown["session"] is None and shown["token"]["id"] == created["id"]
    assert "token" not in shown["token"]  # the record, never the secret


@served()
async def test_the_guard_asks_a_token_for_the_scope_the_request_needs(api, auth, ctx, call):
    session = await signed_in(api, auth, ctx, call)
    _, only_read = await make_token(api, auth, call, session, ["read"], name="r")
    _, only_run = await make_token(api, auth, call, session, ["run"], name="x")
    runs = api.deps.RUNS_CODE
    guard = api.deps.current_principal
    await guard(bearer(api, only_read["token"]), auth)
    with pytest.raises(InsufficientScopeError) as refused:
        await guard(bearer(api, only_read["token"], method="DELETE"), auth)
    assert refused.value.scope == "write"
    with pytest.raises(InsufficientScopeError) as refused:  # a POST that runs code needs run...
        await guard(bearer(api, only_read["token"], method="POST", route_extra=runs), auth)
    assert refused.value.scope == "run"
    await guard(bearer(api, only_run["token"], method="POST", route_extra=runs), auth)
    with pytest.raises(InsufficientScopeError) as refused:  # ...and run is not write
        await guard(bearer(api, only_run["token"], method="POST"), auth)
    assert refused.value.scope == "write"
    with pytest.raises(InsufficientScopeError):  # nor read
        await guard(bearer(api, only_run["token"]), auth)


@served()
async def test_a_bad_or_missing_bearer_is_refused_and_a_cookie_does_not_rescue_it(
    api, auth, ctx, call
):
    session = await signed_in(api, auth, ctx, call)
    for secret in ("", "nxs_wrong", "garbage", session):  # even a valid *session* secret
        request = bearer(api, secret)
        request.cookies = {auth.cookie_name: session}
        with pytest.raises(NotAuthenticatedError, match="API token"):
            await api.deps.current_principal(request, auth)


@served()
async def test_another_authorization_scheme_is_ignored_and_the_cookie_is_used(api, auth, ctx, call):
    session = await signed_in(api, auth, ctx, call)
    request = api.deps.Request(
        headers={"authorization": "Basic dXNlcjpwYXNz"}, cookies={auth.cookie_name: session}
    )
    assert (await api.deps.current_principal(request, auth)).session is not None
    assert (
        api.deps.bearer_secret(api.deps.Request(headers={"authorization": "bearer  abc "})) == "abc"
    )
    assert api.deps.bearer_secret(api.deps.Request(headers={"authorization": "Bearer"})) == ""
    assert api.deps.bearer_secret(api.deps.Request()) is None


@served()
async def test_a_bearer_request_needs_no_trusted_origin_but_a_cookie_request_does(
    api, auth, ctx, call
):
    session = await signed_in(api, auth, ctx, call)
    _, created = await make_token(api, auth, call, session, ["write"])
    evil = {"origin": "https://evil.example"}
    await api.deps.current_principal(bearer(api, created["token"], "POST", **evil), auth)
    cookie_request = api.deps.Request(
        headers=evil, cookies={auth.cookie_name: session}, method="POST"
    )
    with pytest.raises(OriginNotAllowedError):
        await api.deps.current_principal(cookie_request, auth)


@served()
async def test_a_token_cannot_make_list_or_revoke_tokens_or_touch_sessions_or_the_account(
    api, auth, ctx, call
):
    session = await signed_in(api, auth, ctx, call)
    me, created = await make_token(api, auth, call, session, list(SCOPES))
    via_token = await auth.authenticate_token(created["token"])
    body = api.schemas.TokenIn(name="more", scopes=["read"])
    attempts = (
        ("POST", "/auth/tokens", {"body": body}),
        ("GET", "/auth/tokens", {}),
        ("DELETE", "/auth/tokens/{token_id}", {"token_id": created["id"]}),
        ("GET", "/auth/sessions", {}),
        ("DELETE", "/auth/sessions/{session_id}", {"session_id": me.session.id}),
        ("DELETE", "/auth/me", {}),
    )
    for method, path, arguments in attempts:
        with pytest.raises(TokenNotAllowedError):
            await call(method, path, principal=via_token, **arguments)
    assert await auth.authenticate(session) is not None and len(await auth.tokens(me)) == 1


# What a route handler calls when it executes someone's code. A route that calls any of these
# must ask for the `run` scope and be rate limited; this is read from the handlers' own source,
# so a new route that runs code cannot be forgotten by a list that nobody updates.
EXECUTES = {"run_cell", "stream_cell", "stream_notebook", "execute"}
EXECUTES_ON_RUNNER = {"run", "stream"}  # generic names: only when called on the runner


def calls_that_execute(function):
    import ast
    import textwrap

    tree = ast.parse(textwrap.dedent(inspect.getsource(function)))
    calls = [
        node.func
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    ]
    return {
        call.attr
        for call in calls
        if call.attr in EXECUTES
        or (
            call.attr in EXECUTES_ON_RUNNER
            and isinstance(call.value, ast.Name)
            and call.value.id == "runner"
        )
    }


def test_exactly_the_routes_that_run_code_ask_for_the_run_scope_and_are_rate_limited():
    with stubbed() as api:
        routers = (
            api.routes,
            api.runner_routes,
            api.auth_routes,
            api.closure_routes,
            api.diff_routes,
            api.catalog_routes,
            api.terminal_routes,
        )
        declared, executing, limited = set(), set(), set()
        for module in routers:
            for key, (function, options) in module.router.routes.items():
                if (options.get("openapi_extra") or {}).get("x-scope") == "run":
                    declared.add(key)
                if calls_that_execute(function):
                    executing.add(key)
                if options.get("dependencies"):
                    limited.add(key)
        expected = {
            ("POST", "/notebooks/{notebook_id}/cells/{cell_id}/run"),
            ("POST", "/notebooks/{notebook_id}/cells/{cell_id}/run/stream"),
            ("POST", "/notebooks/{notebook_id}/run/stream"),
            ("POST", "/run"),
            ("POST", "/run/stream"),
            ("POST", "/terminal/sessions/{session_id}/exec"),
        }
        assert executing == expected, "a route runs code that this test does not know about"
        assert declared == expected  # every one of them asks for the run scope...
        assert expected <= limited  # ...and every one of them is rate limited
        assert api.deps.RUNS_CODE == {"x-scope": "run"}


def test_the_scopes_the_api_accepts_are_the_scopes_the_service_knows():
    import typing

    with stubbed() as api:
        hint = typing.get_type_hints(api.schemas.TokenIn)["scopes"]  # list[Literal[...]]
        assert set(typing.get_args(typing.get_args(hint)[0])) == set(SCOPES)


# -- demo accounts: rationed, optionally private, and smaller ---------------------------------
def from_address(api, peer, forwarded=None):
    headers = {"user-agent": UA}
    if forwarded:
        headers["x-forwarded-for"] = forwarded
    return api.auth_routes.Request(headers=headers, client=SimpleNamespace(host=peer))


async def start_demo(api, call, peer, forwarded=None, **more):
    return await call("POST", "/auth/demo", request=from_address(api, peer, forwarded), **more)


@served()
async def test_starting_demo_accounts_is_rationed_per_client_address(api, auth, ctx, call):
    for _ in range(3):
        await start_demo(api, call, "203.0.113.5")
    with pytest.raises(api.limits.HTTPException) as refused:
        await start_demo(api, call, "203.0.113.5")
    assert refused.value.status_code == 429 and "Retry-After" in refused.value.headers
    await start_demo(api, call, "203.0.113.6")  # somebody else is not punished for it
    assert auth.stats().demo_users == 4  # the refused attempt made no account


@served({"ARCHE_LIMITS_OVERRIDES": "demo.any=2/60"})
async def test_starting_them_is_also_limited_for_all_addresses_together(api, auth, ctx, call):
    await start_demo(api, call, "203.0.113.1")
    await start_demo(api, call, "203.0.113.2")
    with pytest.raises(api.limits.HTTPException) as refused:
        await start_demo(api, call, "203.0.113.3")
    assert refused.value.status_code == 429


@served()
async def test_a_header_from_a_client_that_is_not_a_trusted_proxy_buys_nothing(
    api, auth, ctx, call
):
    for number in range(3):  # a script that sends a new "client" with every request
        await start_demo(api, call, "203.0.113.5", forwarded=f"198.51.100.{number}")
    with pytest.raises(api.limits.HTTPException):
        await start_demo(api, call, "203.0.113.5", forwarded="198.51.100.99")


@served({"ARCHE_AUTH_TRUSTED_PROXIES": "10.0.0.0/8"})
async def test_behind_a_trusted_proxy_people_are_told_apart_and_forgeries_are_not_believed(
    api, auth, ctx, call
):
    for _ in range(3):  # the proxy says this is one person (whatever they wrote before it)
        await start_demo(api, call, "10.0.0.2", forwarded="6.6.6.6, 198.51.100.7")
    with pytest.raises(api.limits.HTTPException):
        await start_demo(api, call, "10.0.0.2", forwarded=f"{id(auth)}, 198.51.100.7")
    await start_demo(api, call, "10.0.0.2", forwarded="198.51.100.8")  # a different person


@served({"ARCHE_AUTH_DEMO_PASSWORD": "letmein"})
async def test_a_private_demo_needs_its_password_and_guesses_are_rationed(api, auth, ctx, call):
    assert (await call("GET", "/auth/providers"))["demo"]["needs_password"] is True
    with pytest.raises(DemoPasswordError):
        await start_demo(api, call, "203.0.113.5")
    with pytest.raises(DemoPasswordError):
        await start_demo(api, call, "203.0.113.5", body=api.schemas.DemoIn(password="guess"))
    ok = await start_demo(api, call, "203.0.113.5", body=api.schemas.DemoIn(password="letmein"))
    assert ok["user"]["kind"] == "demo"
    with pytest.raises(api.limits.HTTPException) as refused:  # the fourth try of any kind
        await start_demo(api, call, "203.0.113.5", body=api.schemas.DemoIn(password="letmein"))
    assert refused.value.status_code == 429


@served()
async def test_a_demo_account_has_a_smaller_allowance_than_a_member(api, auth, ctx, call):
    limits = ctx.engine.get(LimitsProtocol)
    check = api.limits.rate_limited("run").dependency
    demo = await auth.authenticate((await auth.demo_login()).token)
    for _ in range(10):
        await check(demo, limits)
    with pytest.raises(api.limits.HTTPException) as refused:
        await check(demo, limits)
    assert refused.value.status_code == 429
    member = await auth.authenticate(await signed_in(api, auth, ctx, call))
    for _ in range(30):
        await check(member, limits)
    with pytest.raises(api.limits.HTTPException):
        await check(member, limits)


@served()
async def test_running_a_whole_notebook_costs_five_single_runs(api, auth, ctx, call):
    limits = ctx.engine.get(LimitsProtocol)
    whole = api.limits.rate_limited("run", cost=api.limits.RUN_ALL_COST).dependency
    member = await auth.authenticate(await signed_in(api, auth, ctx, call))
    for _ in range(6):  # 30 / 5
        await whole(member, limits)
    with pytest.raises(api.limits.HTTPException):
        await whole(member, limits)


@served()
async def test_only_a_demo_account_is_kept_from_bash(api, auth, ctx, call):
    demo = await auth.authenticate((await auth.demo_login()).token)
    member = await auth.authenticate(await signed_in(api, auth, ctx, call))
    assert await api.deps.runs_bash(demo) is False
    assert await api.deps.runs_bash(member) is True
