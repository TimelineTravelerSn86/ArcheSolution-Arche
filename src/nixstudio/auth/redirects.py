"""URLs and origins: what may be redirected to, which sites may call, where providers return.

Everything here is a pure function of strings. The rules are strict on purpose: a redirect
target comes from a query parameter, so anything that is not clearly on a site we trust is
refused rather than followed.
"""

from __future__ import annotations

from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

LOOPBACK_HOSTS = ("localhost", "127.0.0.1")
LOGIN_PATH = "/api/auth/login"
CALLBACK_PATH = "/api/auth/callback"
MAX_REDIRECT_CHARS = 512


def origin_of(url: str) -> str | None:
    """``scheme://host[:port]`` as a browser writes it in an ``Origin`` header (lower case,
    default port left out), or None if ``url`` is not a plain http(s) address."""
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    if parts.username is not None or parts.password is not None:
        return None
    host = parts.hostname.lower()
    if ":" in host:  # an IPv6 address: urlsplit took the brackets off
        host = f"[{host}]"
    default = 80 if parts.scheme == "http" else 443
    shown = f":{port}" if port is not None and port != default else ""
    return f"{parts.scheme}://{host}{shown}"


def normalise_url(text: str) -> str:
    """An http(s) base URL without a trailing slash. Raises ``ValueError`` if it is not one."""
    candidate = text.strip()
    parts = urlsplit(candidate)
    if origin_of(candidate) is None or parts.query or parts.fragment:
        raise ValueError("must be an http(s) address such as https://studio.example.com")
    return urlunsplit((parts.scheme, parts.netloc, parts.path.rstrip("/"), "", ""))


def normalise_origins(text: str) -> str:
    """A comma-separated list of origins, checked, cleaned and without repeats."""
    found: list[str] = []
    for item in text.split(","):
        item = item.strip()
        if not item:
            continue
        origin = origin_of(item)
        if origin is None or urlsplit(item).path not in ("", "/"):
            raise ValueError(f"{item!r} is not an origin such as https://app.example.com")
        if origin not in found:
            found.append(origin)
    return ",".join(found)


def loopback_aliases(origin: str) -> tuple[str, ...]:
    """``localhost`` and ``127.0.0.1`` are the same machine. Trusting one trusts the other, so a
    front end opened under either name works."""
    parts = urlsplit(origin)
    if parts.hostname not in LOOPBACK_HOSTS:
        return ()
    other = "127.0.0.1" if parts.hostname == "localhost" else "localhost"
    port = f":{parts.port}" if parts.port else ""
    return (f"{parts.scheme}://{other}{port}",)


def safe_redirect(target: str | None, *, frontend_url: str, origins: tuple[str, ...]) -> str | None:
    """The address to send the browser to after sign-in, or None if ``target`` is not safe.

    A path on the front end (``/notebooks/3``) is resolved against the front end's origin. A
    full address is accepted only if its origin is one of ``origins``. Anything else (another
    site, ``//host``, ``javascript:``, backslashes, control characters, non-ASCII, anything
    long) is refused.
    """
    if not target or len(target) > MAX_REDIRECT_CHARS or not target.isascii():
        return None
    if any(ord(char) < 0x20 or ord(char) == 0x7F or char == "\\" for char in target):
        return None
    if target.startswith("/"):
        if target.startswith("//"):
            return None
        base = origin_of(frontend_url)
        return None if base is None else base + target
    origin = origin_of(target)
    if origin is None or origin not in origins:
        return None
    return target


def with_query(url: str, **params: str) -> str:
    """``url`` with more query parameters, keeping the ones it has."""
    parts = urlsplit(url)
    query = urlencode([*parse_qsl(parts.query, keep_blank_values=True), *params.items()])
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, parts.fragment))


def login_url(public_url: str, provider: str) -> str:
    return f"{public_url}{LOGIN_PATH}/{provider}"


def callback_url(public_url: str, provider: str) -> str:
    """The address a provider sends the person back to: register exactly this with it."""
    return f"{public_url}{CALLBACK_PATH}/{provider}"
