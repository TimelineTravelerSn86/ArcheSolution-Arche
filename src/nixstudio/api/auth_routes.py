"""The sign-in routes. Thin on purpose: read the request, call the service, shape the answer.

Public: ``providers``, ``login``, ``callback`` and ``demo`` (a person has no session yet).
Everything else needs one; of that, only ``me`` can also be asked with an API token. Managing
tokens, sessions and the account is for a signed-in browser alone (the service refuses a token).

Errors are not caught here, with one exception: the callback is a page the browser navigates to,
so a failed sign-in sends the person back to the front end with ``?auth_error=<code>`` instead of
showing them a JSON error.

Cookies are set with ``Response.set_cookie`` from specs the service builds, so the rules
(HttpOnly, SameSite, Secure) are decided in one place.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query, Request, Response

from arche.hosts.fastapi import Provide
from nixstudio.api.deps import CurrentUser, same_origin, user_agent
from nixstudio.api.limits import Limits, charge
from nixstudio.api.schemas import (
    DemoIn,
    ErasedOut,
    LoginSessionOut,
    MeOut,
    NewTokenOut,
    ProvidersOut,
    SignedInOut,
    TokenIn,
    TokenOut,
)
from nixstudio.auth import AuthProtocol, LoginError, LoginResult

router = APIRouter(tags=["auth"], dependencies=[same_origin])

Auth = Annotated[AuthProtocol, Provide(AuthProtocol)]
_NO_STORE = {"Cache-Control": "no-store"}


def _go(url: str) -> Response:
    """A redirect the browser follows with a GET, whatever it just sent."""
    return Response(status_code=303, headers={"Location": url, **_NO_STORE})


def _sign_in(response: Response, auth: AuthProtocol, result: LoginResult) -> None:
    response.set_cookie(**auth.session_cookie(result.token, result.max_age).set_kwargs())


# -- how to sign in -----------------------------------------------------------------------
@router.get(
    "/auth/providers",
    response_model=ProvidersOut,
    summary="How can someone sign in?",
)
async def list_providers(auth: Auth) -> dict[str, Any]:
    """The configured providers with the address to send the browser to for each, whether demo
    accounts are on, and whether sign-in is required at all."""
    return auth.status().to_dict()


@router.get(
    "/auth/login/{provider}",
    response_class=Response,
    status_code=302,
    summary="Start signing in with a provider",
    responses={
        302: {"description": "Redirects to the provider. Keep the cookie it sets."},
        404: {"description": "That provider is not configured."},
        503: {"description": "Too many sign-ins are in progress."},
    },
)
async def start_login(
    provider: str,
    auth: Auth,
    redirect: Annotated[
        str | None,
        Query(description="Where to go afterwards: a path on the front end, or an allowed URL."),
    ] = None,
) -> Response:
    """Send the browser here (a link works). It is redirected to the provider and comes back
    to the callback, which opens the session and returns it to the front end. A ``redirect``
    that is not on a trusted site is ignored."""
    start = await auth.begin_login(provider, redirect)
    response = Response(status_code=302, headers={"Location": start.url, **_NO_STORE})
    response.set_cookie(**auth.binding_cookie(start.binding).set_kwargs())
    return response


@router.get(
    "/auth/callback/{provider}",
    response_class=Response,
    status_code=303,
    summary="Where a provider sends the person back (not called directly)",
    responses={303: {"description": "Redirects to the front end, with ?auth_error=… on failure."}},
)
async def finish_login(
    provider: str,
    request: Request,
    auth: Auth,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> Response:
    """Register ``<auth_public_url>/api/auth/callback/<provider>`` with the provider as the
    redirect address. On success this sets the session cookie; on failure the browser goes to
    the front end with ``auth_error`` set to ``denied``, ``invalid`` or ``provider``."""
    try:
        result = await auth.complete_login(
            provider,
            code=code or "",
            state=state or "",
            binding=request.cookies.get(auth.binding_cookie_name, ""),
            agent=user_agent(request),
            error=error,
        )
    except LoginError as failure:
        response = _go(auth.failure_redirect(failure.code))
    else:
        response = _go(result.redirect)
        _sign_in(response, auth, result)
    response.delete_cookie(**auth.clear_binding_cookie().delete_kwargs())
    return response


@router.post(
    "/auth/demo",
    response_model=SignedInOut,
    status_code=201,
    summary="Start a throw-away demo account",
    responses={
        403: {"description": "Demo accounts are switched off, or the password is wrong."},
        429: {"description": "Too many started from this address, or from everywhere."},
        503: {"description": "Too many demo accounts exist right now."},
    },
)
async def start_demo(
    request: Request,
    response: Response,
    auth: Auth,
    limits: Limits,
    body: DemoIn | None = None,
) -> dict[str, Any]:
    """An account of your own that ends, with everything in it, after a day (the server's
    ``auth_demo_ttl``). The session cookie is set on the answer. Starting one is rationed: a few
    per client address, and a limit for everyone together. Where the server asks for a password
    (`demo.needs_password` in `/auth/providers`), send it as `{"password": "..."}`."""
    peer = request.client.host if request.client else None
    address = auth.client_address(peer, request.headers.get("x-forwarded-for"))
    charge(limits, "demo", address)  # before the password, so guesses are rationed too
    charge(limits, "demo.any", "*")
    result = await auth.demo_login(
        agent=user_agent(request), password=body.password if body else None
    )
    _sign_in(response, auth, result)
    response.headers.update(_NO_STORE)
    return result.to_dict()


# -- the signed-in person -----------------------------------------------------------------
@router.get(
    "/auth/me",
    response_model=MeOut,
    summary="Who am I?",
    responses={401: {"description": "Not signed in (or the session ended)."}},
)
async def me(principal: CurrentUser, auth: Auth, response: Response) -> dict[str, Any]:
    """The account and session behind the cookie: how a front end learns whether to show the
    sign-in page. In open mode with nobody signed in it is the built-in local user."""
    response.headers.update(_NO_STORE)
    return {
        "user": principal.user.to_dict(),
        "session": principal.session.to_dict(current=True) if principal.session else None,
        "mode": auth.mode,
        "token": principal.token.to_dict() if principal.token else None,
    }


@router.post(
    "/auth/logout",
    status_code=204,
    response_class=Response,
    summary="Sign out of this browser",
)
async def logout(request: Request, auth: Auth) -> Response:
    """Ends this browser's session and clears its cookie. Fine to call with no session."""
    principal = await auth.authenticate(request.cookies.get(auth.cookie_name))
    if principal is not None:
        await auth.logout(principal)
    response = Response(status_code=204)
    response.delete_cookie(**auth.clear_session_cookie().delete_kwargs())
    return response


@router.get(
    "/auth/sessions",
    response_model=list[LoginSessionOut],
    summary="The browsers signed in to this account",
    responses={401: {"description": "Not signed in."}},
)
async def list_sessions(principal: CurrentUser, auth: Auth) -> list[dict[str, Any]]:
    current = principal.session.id if principal.session else None
    sessions = await auth.sessions(principal)
    return [session.to_dict(current=session.id == current) for session in sessions]


@router.delete(
    "/auth/sessions/{session_id}",
    status_code=204,
    response_class=Response,
    summary="Sign one browser out",
    responses={
        401: {"description": "Not signed in."},
        404: {"description": "No such session on this account."},
    },
)
async def revoke_session(session_id: str, principal: CurrentUser, auth: Auth) -> Response:
    """Sign out any of your sessions by its id. Revoking the one you are using clears the
    cookie too."""
    await auth.revoke_session(principal, session_id)
    response = Response(status_code=204)
    if principal.session is not None and principal.session.id == session_id:
        response.delete_cookie(**auth.clear_session_cookie().delete_kwargs())
    return response


@router.delete(
    "/auth/me",
    response_model=ErasedOut,
    summary="Delete my account and everything in it",
    responses={
        401: {"description": "Not signed in."},
        503: {"description": "Some data could not be removed: nothing was deleted, try again."},
    },
)
async def delete_me(principal: CurrentUser, auth: Auth, response: Response) -> dict[str, Any]:
    """Erases the notebooks and terminals first, then the account and all its sessions. This
    cannot be undone."""
    removal = await auth.delete_account(principal)
    response.delete_cookie(**auth.clear_session_cookie().delete_kwargs())
    return removal.to_dict()


# -- API tokens ---------------------------------------------------------------------------
@router.post(
    "/auth/tokens",
    response_model=NewTokenOut,
    status_code=201,
    summary="Make an API token",
    responses={
        401: {"description": "Not signed in."},
        403: {"description": "A token cannot make tokens, and demo accounts have none."},
        409: {"description": "The account already has as many tokens as it may."},
        422: {"description": "No name, an unknown scope, or a lifetime that is not allowed."},
    },
)
async def create_token(
    body: TokenIn, principal: CurrentUser, auth: Auth, response: Response
) -> dict[str, Any]:
    """A secret for a script or CI job, to send as `Authorization: Bearer <token>`. It acts as
    you, but only within the scopes you give it, and it ends on its own. **The secret is in
    this answer only**: nothing else can show it again."""
    ttl = None if body.ttl_days is None else body.ttl_days * 86_400.0
    issued = await auth.create_token(principal, body.name, body.scopes, ttl=ttl)
    response.headers.update(_NO_STORE)
    return issued.to_dict()


@router.get(
    "/auth/tokens",
    response_model=list[TokenOut],
    summary="Your API tokens",
    responses={401: {"description": "Not signed in."}, 403: {"description": "Not for tokens."}},
)
async def list_tokens(principal: CurrentUser, auth: Auth) -> list[dict[str, Any]]:
    """Name, scopes, when each was last used and when it ends. Never the secrets."""
    return [token.to_dict() for token in await auth.tokens(principal)]


@router.delete(
    "/auth/tokens/{token_id}",
    status_code=204,
    response_class=Response,
    summary="Revoke an API token",
    responses={
        401: {"description": "Not signed in."},
        403: {"description": "Not for tokens."},
        404: {"description": "No such token on this account."},
    },
)
async def revoke_token(token_id: str, principal: CurrentUser, auth: Auth) -> Response:
    """It stops working at once."""
    await auth.revoke_token(principal, token_id)
    return Response(status_code=204)
