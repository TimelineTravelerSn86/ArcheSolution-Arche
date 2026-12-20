# Step 11: limit what a cell can take, and who can ask

## Why

Step 10 made the runner fair between people. It could not stop one cell from taking too much:
the child process had a timeout and an output cap, but no memory or CPU limit, so one
expression could use a lot of memory or burn every core until the timeout. And everything that
could be reached with a browser could only be reached with a browser: a script had no way to
sign in. This step caps the first and adds the second.

## What was built

### Resource caps for one cell (`nixstudio.runner.confine`)

A cell now runs with POSIX resource limits, applied by a tiny launcher that sets them and then
replaces itself with the real program (`execv`), so the process id, process group and pipes are
the ones the runner already supervises. It is a launcher and not `preexec_fn` because the server
is multi-threaded, and Python code running between `fork` and `exec` can deadlock on a lock
another thread happens to hold.

| Setting | Default | Limit |
|---|---|---|
| `runner_memory_limit_mb` | 2048 | address space (`RLIMIT_AS`) |
| `runner_cpu_factor` | 4.0 | CPU seconds per second of the cell's timeout (`RLIMIT_CPU`) |
| `runner_file_limit_mb` | 64 | the largest file a cell may write (`RLIMIT_FSIZE`) |

`0` switches a cap off. Core dumps are always off. The CPU cap is above 1 on purpose, because
Nix's garbage collector uses several threads; what it adds to the wall-clock timeout is a bound
on a program that spins on many cores at once. When the CPU or file cap is what stopped a cell,
its stderr ends with a line saying so and naming the setting. Running out of memory shows up as
the program's own out-of-memory error.

Two details worth knowing, both found by running real processes under real limits:

* Python ignores `SIGPIPE` and `SIGXFSZ` for itself, and an ignored signal stays ignored across
  `exec`. The launcher restores both. Without that, `yes | head` in a bash cell fails with
  "Broken pipe" errors and the file-size cap becomes a write error instead of a stop.
* glibc reserves 64 MiB of address space for every thread's memory arena, which a threaded
  program would count against the address-space cap long before it used the memory. With a
  memory cap set, the cell gets `MALLOC_ARENA_MAX=2`.

### Scoped API tokens (`nixstudio.auth`)

A signed-in member can make tokens for scripts and CI. A token is a secret
(`nxs_` + 43 random characters) sent as `Authorization: Bearer <token>`. It acts as its owner,
within its scopes, and always ends.

| Scope | Allows |
|---|---|
| `read` | every request that only looks (`GET`, `HEAD`, ...) |
| `write` | every other request, except the ones that run code |
| `run` | the routes that run code: notebook cells, `/run`, `/run/stream`, terminal commands |

The scopes are independent: `run` does not include `read` or `write`. A route that runs code says
so with `openapi_extra={"x-scope": "run"}`, so the API's own documentation shows it as well.

* `POST /api/auth/tokens` makes one (`name`, `scopes`, optional `ttl_days`). The secret is in that
  answer only; the database keeps its hash, so a copy of the database cannot be used to call the
  API, and a list shows the name, scopes, last four characters, last use and expiry.
* `GET /api/auth/tokens` lists them, `DELETE /api/auth/tokens/{id}` revokes one, at once.
* A bad token is `401` with `WWW-Authenticate: Bearer`; a valid one without the scope is `403`
  with `error="insufficient_scope"` and the scope it needed.

| Setting | Default | |
|---|---|---|
| `auth_token_ttl` | 90 days | lifetime when the caller does not choose |
| `auth_token_max_ttl` | 365 days | the longest a token may be made to last |
| `auth_max_tokens` | 20 | per account |

Migration 2 adds the `auth_tokens` table; a database made at version 1 upgrades in place.

| Proposition | Statement |
|---|---|
| 11.1 | A cap that is set is in force in the cell's process before its first instruction |
| 11.2 | A limit is never above what the server itself has; one that cannot be applied stops the cell (status 125) instead of running it uncapped |
| 11.3 | A request made with a token needs a scope the token holds: `read` or `write` by method, `run` where the route says so |
| 11.4 | A token cannot make, list or revoke tokens, nor touch sessions or the account: the service refuses, whatever the route does |
| 11.5 | A token ends no later than `auth_token_max_ttl` after it was made, and is refused from its expiry on |
| 11.6 | Ending an account ends its tokens; signing out does not |
| 11.7 | The secret exists in the clear only in the answer that created it |

`tests/test_nixstudio/test_runner_caps.py` checks 11.1 and 11.2 by reading the limits back from
inside a real process and by hitting each cap. `test_auth_tokens.py` and
`test_auth_routes_stub.py` check 11.3 to 11.7. Each security rule was also checked by breaking it
on purpose and seeing a test fail. `test_app_fastapi_tokens.py` runs the same through real
FastAPI where it is installed.

## Decisions

* **Redis stays out of Nix Studio.** `arche.ext.redis` is kept, tested and optional (the `redis`
  extra, a `redis` devenv profile for its integration tests, `examples/redis_demo.py`), but
  nothing in the application uses it: terminal sessions are in memory anyway, so shared rate
  limits alone would not allow a second server process. `[redis]` is gone from `arche.toml`,
  which also ends the "unknown settings ignored" warning at every start.
* **The template leftovers are gone:** Postgres, Alembic, MinIO and Mailpit in the dev
  environment, the dead `myproj:seed` task and the `worker` process, the Postgres job of the CI
  workflow, and the empty `billing` module. `db-shell` opens the SQLite file instead.
* **CI** has the `real-nix` job Step 8 described, and the integration job starts Redis with
  `devenv --profile redis`.
* **Deployment** is a `Dockerfile`, `compose.yaml` and `docs/deploy.md`.

## After applying

```sh
uv lock                          # pyproject.toml dropped sqlalchemy, alembic and psycopg
fmt && check                     # formatting of the new files, then lint, types, audit, tests
git diff arche.lock              # 6 settings, the new protocol members, two versions to 0.2.0
```

`arche.lock` is already regenerated. The `real-nix` CI job is the first place the default memory
cap meets a real `nix-instantiate`; if a legitimate evaluation fails there with an
out-of-memory error, raise `runner_memory_limit_mb`.

## Limits

* The caps need Linux. Elsewhere nothing is wrapped and the runner says so when it starts.
* The memory cap is on virtual address space, not on what is resident, so it is deliberately
  generous. It stops a runaway allocation; it is not a quota.
* A cell can still fork and write to the disk within its file-size cap, and a bash cell is
  otherwise not sandboxed. Bash cells stay off by default.
* Tokens belong to members only. Demo accounts last a day and the local user is shared, so
  neither has any. Requests made with a token are charged to its owner's allowance, like the
  owner's own.
* Scopes are coarse on purpose (three, for the whole account). Tokens limited to one notebook,
  rotation, and e-mail sign-in links are not built.
* Only one server process is supported (see `docs/deploy.md`).

## Next step (12)

The browser app, then whatever running it in public shows is missing.
