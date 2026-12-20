# Nix Studio, step 6: sign-in

Who is asking. Until now every request was one built-in user, `demo`. Now a person signs in with
Google or GitHub, or starts a throw-away demo account, and everything they make (notebooks,
terminals) belongs to them alone. Every route except the sign-in ones needs a session.

```
GET  /api/auth/login/{provider}     -> the provider (Google / GitHub) -> GET /api/auth/callback/{provider}
POST /api/auth/demo                 -> a demo account, one click, no provider
every other route                   -> needs the session cookie (or auth_mode = "open")
```

The front end is yours; this step is the whole backend side: accounts, sessions, the two OAuth
flows, demo accounts, route protection, CORS for the browser app, and erasing an account's data.

## Layout

```
src/nixstudio/auth/         NEW  the module, same anatomy as every other
  protocols.py                   AuthProtocol (what the API uses), AccountStore, OAuthProvider,
                                 OAuthHttp, OwnerEraser, AuthSettings
  properties.py                  the 22 reserved auth_* settings
  models.py / errors.py          plain dataclasses, domain errors
  service.py                     what signing in *means*: flows, sessions, demo, purge, erasing
  store.py + migrations.py       the sqlite adapter and its schema (hashes only, no secrets)
  providers/                     google.py, github.py (OAuth code flow + PKCE), base.py
  adapters/httpx_client.py       the real HTTP client (httpx, imported lazily)
  erasers.py                     erase an owner's notebooks / close their terminals
  tokens.py redirects.py cookies.py   pure helpers: secrets and hashes, safe redirects and
                                 origins, cookie specs
  api.py                         AuthApi: requires the database, may use notebooks and terminal
src/nixstudio/api/          auth_routes.py, cors.py (new); deps.py, errors.py, schemas.py (changed)
src/nixstudio/app.py        build_engine() also uses AuthApi; create_app() guards the routers
src/nixstudio/notebooks/    erase_owner() on the service, delete_all() on the store (changed)
```

## 1. What to do on your side

Nothing to install: `httpx` is already a dependency.

- **Local, one person, no sign-in:** `ARCHE_AUTH_MODE=open` (or `[auth] mode = "open"`). Anonymous
  requests act as the built-in owner `demo`, exactly as before, so your existing notebooks are
  still there. Never use this where anyone else can reach the server: a real bash cell runs as
  you.
- **Anything shared:** leave the default, `required`. Notebooks you made under `demo` belong to
  that built-in owner; export them (`/api/notebooks/{id}/export`) and import them after signing
  in, or keep using open mode for yourself.
- **Google:** create an OAuth client (type: Web application) in the Google Cloud console, add
  `<auth_public_url>/api/auth/callback/google` as an authorized redirect URI, then set
  `ARCHE_AUTH_GOOGLE_CLIENT_ID` and `ARCHE_AUTH_GOOGLE_CLIENT_SECRET`.
- **GitHub:** create an OAuth App (Settings, Developer settings), set its callback URL to
  `<auth_public_url>/api/auth/callback/github`, then set `ARCHE_AUTH_GITHUB_CLIENT_ID` and
  `ARCHE_AUTH_GITHUB_CLIENT_SECRET`.
- **Secrets** go in `.env` (see `.env.example`), never in `arche.toml`; settings hide their values.
- Open the API under the host you put in `auth_public_url` (cookies belong to a host:
  `localhost:8000` and `127.0.0.1:8000` are different to a browser). The default devenv process
  listens on 127.0.0.1; use `http://127.0.0.1:8000` there, or change `auth_public_url`.

`pyproject.toml` also ignores ruff's S105/S106 (made-up secrets) for tests. Then, as always:

```sh
uv sync
ruff format . && ruff check . && uv run mypy src && uv run pytest
```

## 2. How it works

**A session** is 32 random bytes in an `HttpOnly`, `SameSite=Lax` cookie (`nixstudio_session`).
The database keeps only its SHA-256, so a copy of the database cannot sign anyone in. A session
ends `auth_session_ttl` (7 days) after it was last used, and never later than
`auth_session_max_age` (30 days) after it started. The cookie itself lasts the maximum; the server
decides when it really ends. Using a session renews it at most every
`auth_session_touch_interval` (5 minutes), so reads are not writes. An account keeps at most
`auth_max_sessions` browsers; the oldest is signed out.

**Signing in with a provider** is the OAuth 2 authorization code flow with PKCE:

1. `GET /api/auth/login/google?redirect=/notebooks/3` stores a started sign-in (random `state`,
   PKCE verifier, and a hash of a second secret) and redirects to Google. That second secret is
   put in a short-lived cookie scoped to `/api/auth`, so only the browser that *started* the
   sign-in can finish it (no login CSRF).
2. Google sends the browser to `/api/auth/callback/google?code=…&state=…`. The started sign-in is
   used up at once (single use, even if the next checks fail), must not have expired
   (`auth_login_ttl`, 10 minutes), must be for this provider, and the cookie must match.
3. The code is traded for a token (with the PKCE verifier), the person's details are read, the
   account is found or created, and a session is opened. The browser is redirected to the front
   end with the cookie set.
4. Any failure redirects the browser to `<frontend>?auth_error=<code>` instead of showing JSON:
   `denied` (they refused), `invalid` (expired, reused, other browser) or `provider` (Google or
   GitHub could not confirm who they are).

`redirect` may be a path on the front end or a full URL on a trusted origin; anything else (another
site, `//host`, `javascript:`, backslashes, control characters, non-ASCII, long) is ignored.

**Accounts** are keyed by `(provider, the provider's own id)`. They are never linked by email: an
email at one provider proves nothing about the same address at another. An email is stored only if
the provider vouches for it (Google's `email_verified`, GitHub's verified primary).

**Demo accounts** (`POST /api/auth/demo`) are real, isolated accounts that end, with their
notebooks and terminals, after `auth_demo_ttl` (a day). At most `auth_demo_max_accounts` exist at
once. A demo session is not extended by use.

**Open mode** (`auth_mode = "open"`): a request with no session is the built-in owner `demo`; one
with a session is that person. Switch it at runtime with `settings.set("auth_mode", ...)`.

**Browser safety.** A request that changes something (not GET, HEAD, OPTIONS) from a browser
carries an `Origin` header; if it names a site that is not the front end, this API or one of
`auth_allowed_origins` (each with its `localhost`/`127.0.0.1` twin), it is refused with 403, **in
open mode too**: that stops a web page you visit from driving the server on your own machine.
Requests with no `Origin` (curl, another server) pass; they cannot use a browser's cookie. The same
origins get CORS with credentials, never `*`, and `X-Current-Revision` and friends are exposed so
the front end can read them.

**Deleting an account** erases every owner's data first (`NotebooksEraser`, `TerminalEraser`), then
the account and its sessions. If anything cannot be erased the account stays and the call fails,
so nothing is ever left without an owner. Expired demo accounts go the same way, alongside
sign-ins, and when the server starts.

## 3. The API

Everything is under `/api`. **Public:** `auth/providers`, `auth/login/{provider}`,
`auth/callback/{provider}`, `POST auth/demo`, and `/health`, `/docs`, `/openapi.json`.

| Method and path | Does |
|---|---|
| `GET /auth/providers` | `{mode, providers: [{id, label, login_url}], demo: {enabled, ttl}}`: what to show on the sign-in page |
| `GET /auth/login/{provider}?redirect=` | 302 to the provider, and a short-lived cookie (use a link, or navigate) |
| `GET /auth/callback/{provider}` | where the provider returns; sets the session, 303 to the front end |
| `POST /auth/demo` | 201 `{user, expires_at}`, sets the session cookie |
| `GET /auth/me` | `{user, session, mode}`; 401 when not signed in: the front end's "am I signed in?" |
| `POST /auth/logout` | 204, ends this browser's session and clears the cookie (fine with no session) |
| `GET /auth/sessions` | the browsers signed in to this account, `current` marked |
| `DELETE /auth/sessions/{id}` | 204, sign one browser out (the current one clears the cookie too) |
| `DELETE /auth/me` | `{erased: {notebooks, terminal}}`, deletes the account and everything in it |

| Status | Means |
|---|---|
| 401 | no valid session: sign in (or it ended) |
| 403 | a browser request from a site that is not trusted; demo accounts are off |
| 404 | no such provider (not configured), or no such session on this account |
| 502 | a provider failed (only on API calls; the callback redirects instead) |
| 503 | too many sign-ins or demo accounts right now; some data could not be erased |

### For the front end

```js
// every call to the API carries the cookie
fetch(`${API}/api/notebooks`, { credentials: "include" });

// am I signed in?   401 => show the sign-in page
const me = await fetch(`${API}/api/auth/me`, { credentials: "include" });

// the buttons: link to the login_url of each provider from /api/auth/providers,
//   e.g. `${API}/api/auth/login/github?redirect=/notebooks`
// demo:  fetch(`${API}/api/auth/demo`, { method: "POST", credentials: "include" })
// failure: the browser comes back to FRONT/?auth_error=denied|invalid|provider
```

The front end and API must be the same *site* (`localhost:5173` and `localhost:8000`,
`app.example.com` and `api.example.com`) for `SameSite=Lax` cookies. For different sites set
`auth_cookie_samesite = "none"` (cookies become `Secure`, so HTTPS) and list the front end in
`auth_allowed_origins`.

## 4. Settings

All are read live except what feeds CORS (`auth_frontend_url`, `auth_public_url`,
`auth_allowed_origins`), which is read when the app is built.

| Key | Default | Meaning |
|---|---|---|
| `auth_mode` | `required` | `required`, or `open` (nobody signs in; anonymous = built-in owner `demo`). |
| `auth_public_url` | `http://localhost:8000` | Where browsers reach this API; providers return to `<this>/api/auth/callback/<provider>`. |
| `auth_frontend_url` | `http://localhost:5173` | Where people land after signing in; a trusted origin. |
| `auth_allowed_origins` | *(empty)* | More trusted sites, comma-separated. |
| `auth_cookie_name` | `nixstudio_session` | Session cookie name. |
| `auth_cookie_secure` | `auto` | `always`, `never`, or `auto` (secure when `auth_public_url` is https). |
| `auth_cookie_samesite` | `lax` | `lax`, `strict`, or `none` (forces secure). |
| `auth_session_ttl` | `604800` | Seconds a session lasts after its last use. |
| `auth_session_max_age` | `2592000` | Seconds after which a session ends however often it is used. |
| `auth_session_touch_interval` | `300` | A session is renewed at most this often. |
| `auth_max_sessions` | `10` | Browsers per account; the oldest is signed out. |
| `auth_login_ttl` | `600` | Seconds a started sign-in stays valid. |
| `auth_max_pending_logins` | `2000` | Sign-ins in progress at once; beyond that 503. |
| `auth_demo_enabled` | `true` | Allow demo accounts. |
| `auth_demo_ttl` | `86400` | Seconds a demo account lasts. |
| `auth_demo_max_accounts` | `200` | Demo accounts at once; beyond that 503. |
| `auth_purge_interval` | `300` | Seconds between clean-ups of what expired (0 = every time). |
| `auth_http_timeout` | `10` | Seconds to wait for Google or GitHub. |
| `auth_google_client_id` / `_secret` | *(empty)* | Google is on when both are set. |
| `auth_github_client_id` / `_secret` | *(empty)* | GitHub is on when both are set. |

`/health` shows `nixstudio.auth` (mode, providers on, demo, user/session counts) and is *degraded*
when `required` mode has no way for anyone to sign in.

## 5. How it plugs into arche

- `AuthApi` provides `AuthProtocol` and **requires** `DatabaseProtocol` (its three tables exist
  before it starts). `NotebooksProtocol` and `TerminalProtocol` are optional: when present, they
  are wrapped as `OwnerEraser`s. The notebooks and terminal modules do not know accounts exist.
- Providers, the HTTP client, the storage and extra erasers are ports:
  `AuthApi(providers={...}, http=..., store_factory=..., erasers=[...])`. A provider is a factory
  from the current settings, so changing a client id takes effect at once.
- `api/deps.py` is the only place a request becomes an owner: `current_principal` (origin check,
  then the cookie) guards every router in `create_app`; `Owner` hands the route its owner id.
  Nothing in `closure`, `diff`, `runner` or `catalog` changed.

## 6. Things to know

- **Not in this step:** passwords or email sign-in, account linking, API tokens for scripts (a
  session cookie only), per-IP rate limiting of sign-in and demo creation (do it at the reverse
  proxy: anyone can start demo accounts up to `auth_demo_max_accounts`), email verification flows,
  admin roles.
- **Google tokens are not verified as JWTs:** the token comes straight from Google's token endpoint
  over TLS and the person's details are read with it from the userinfo endpoint.
- **Real execution is still not a sandbox** (step 1): a signed-in person's bash cell runs as the
  server's user when `runner_bash_enabled` is on. Sign-in decides *who*, not *what they may do*.
- Behind a proxy that terminates TLS set `auth_public_url` to the https address; cookies become
  `Secure` by themselves.

## 7. Tests

```sh
uv run pytest tests/test_nixstudio -k auth
```

`test_auth_helpers`, `_providers`, `_store`, `_service`, `_engine` and `_routes_stub` run without
FastAPI. `test_app_fastapi_auth.py` is the first real check through FastAPI (skipped without it).
The existing `test_app_fastapi*.py` files now run with `ARCHE_AUTH_MODE=open`: they are about the
API, not sign-in.
