"""Who is asking. The only place that turns a request into an owner.

``current_principal`` takes the credential a request carries: an API token in
``Authorization: Bearer`` (then it must have the scope the route needs), or else the session in
the cookie after checking that a browser request comes from a site we trust (or, in open mode
with neither, the built-in owner). Every router of the app depends on it, so nothing is
reachable without it; ``Owner`` hands the resulting owner string to the routes that scope their
data by it, and no other module ever looks at anything but that string.

Which scope a request needs: ``read`` for a request that only looks, ``write`` for any other,
and ``run`` for the routes that execute code, which say so with ``openapi_extra=RUNS_CODE`` (so
the API's own documentation shows it too).
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request

from arche.hosts.fastapi import Provide
from nixstudio.auth import (
    BUILTIN_OWNER,
    SCOPE_RUN,
    AuthProtocol,
    NotAuthenticatedError,
    Principal,
    UserKind,
    scope_for_method,
)
from nixstudio.workspace import acting_user

#: Kept for code that imported it: the owner of everything while nobody has to sign in.
DEMO_OWNER = BUILTIN_OWNER

Auth = Annotated[AuthProtocol, Provide(AuthProtocol)]

#: The OpenAPI extension that names the scope a route needs when its method does not say it.
SCOPE_EXTENSION = "x-scope"
#: ``openapi_extra`` for a route that runs code: an API token needs the ``run`` scope for it.
RUNS_CODE = {SCOPE_EXTENSION: SCOPE_RUN}


async def origin_guard(request: Request, auth: Auth) -> None:
    """Refuse a browser request that changes something when another site made it."""
    auth.check_origin(request.method, request.headers.get("origin"))


def bearer_secret(request: Request) -> str | None:
    """The secret in ``Authorization: Bearer <secret>`` (empty if there is none after the
    word), or None when the request does not use that scheme at all."""
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    return value.strip() if scheme.lower() == "bearer" else None


def required_scope(request: Request) -> str:
    """What an API token needs to make this request (see the module note)."""
    route = (getattr(request, "scope", None) or {}).get("route")
    extra = getattr(route, "openapi_extra", None) or {}
    return str(extra.get(SCOPE_EXTENSION) or scope_for_method(request.method))


async def current_principal(request: Request, auth: Auth) -> Principal:
    """The user behind this request (and the session or API token that proved it), or 401.
    FastAPI runs this once per request however many routes and routers depend on it.

    A request with a bearer token is judged by the token alone (a cookie sent along is
    ignored), and the browser origin check is skipped: it guards against a cookie the browser
    attaches by itself, and a bearer token is never attached that way."""
    principal = await _resolve(request, auth)
    notebook = str(getattr(request, "path_params", {}).get("notebook_id", ""))
    acting_user.set((principal.owner, principal.user.kind.value, notebook))
    return principal


async def _resolve(request: Request, auth: AuthProtocol) -> Principal:
    secret = bearer_secret(request)
    if secret is None:
        auth.check_origin(request.method, request.headers.get("origin"))
        return await auth.resolve(request.cookies.get(auth.cookie_name))
    principal = await auth.authenticate_token(secret)
    if principal is None:
        raise NotAuthenticatedError("the API token is not valid, has expired or was revoked")
    auth.require_scope(principal, required_scope(request))
    return principal


async def current_owner(principal: Annotated[Principal, Depends(current_principal)]) -> str:
    return principal.owner


def user_agent(request: Request) -> str:
    return request.headers.get("user-agent", "")


async def runs_bash(principal: Annotated[Principal, Depends(current_principal)]) -> bool:
    """Whether this caller may run bash cells: bash is the one kind of cell that is not confined
    by what it computes, so a throw-away demo account (which anyone can make) may not."""
    return principal.user.kind is not UserKind.DEMO


CurrentUser = Annotated[Principal, Depends(current_principal)]
Owner = Annotated[str, Depends(current_owner)]
CanRunBash = Annotated[bool, Depends(runs_bash)]

#: Dependencies that guard a whole router (see ``nixstudio.app.create_app``).
authenticated = Depends(current_principal)
same_origin = Depends(origin_guard)
