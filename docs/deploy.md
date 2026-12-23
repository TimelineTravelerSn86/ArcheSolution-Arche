# Running Nix Studio

One container, one process, one SQLite file.

```sh
docker build -t nixstudio .
docker run -p 8000:8000 -v nixstudio-data:/data nixstudio      # or: docker compose up --build
curl http://localhost:8000/health                              # what is up, and what is degraded
```

The image runs as a user that owns only `/data`, starts `uvicorn` on port 8000 and logs JSON to
standard output. The API documentation is at `/docs`.

## Settings

Every setting is a variable: `ARCHE_<NAME>` in upper case (`auth_public_url` is
`ARCHE_AUTH_PUBLIC_URL`). The image reads `arche.toml` as the lowest layer; an environment
variable wins. `arche.lock` lists every setting, its default and the module that owns it. The ones a
deployment sets:

| Setting | Why |
|---|---|
| `auth_public_url` | Where browsers reach the API. An `https://` address also makes the session cookie `Secure`. Providers send people back here. |
| `auth_frontend_url` | Where the browser app lives (CORS, and where a finished sign-in returns to). |
| `auth_google_client_id/secret`, `auth_github_client_id/secret` | Sign-in with a provider. Without them only demo accounts work. Never put secrets in `arche.toml`. |
| `auth_mode` | Keep `required`. `open` means nobody has to sign in and is for one person on their own machine. |
| `auth_demo_enabled` | Turn off for a server that should not hand out throw-away accounts. |
| `auth_demo_password` | Makes demo accounts private: starting one needs this password. |
| `auth_trusted_proxies` | **Set it behind a reverse proxy.** The proxies' addresses (or `unix` for a unix socket); only they are believed about who the client is. Without it everyone looks like the proxy and shares one fair-use allowance. |
| `limits_store` | `memory` (one process) or `database` (several processes share the allowances). |
| `runner_sandbox` | `bubblewrap` (default) confines bash cells; `none` runs them unconfined. |
| `telemetry_metrics_token` | Protects `/metrics`. Set it for anything reachable from the internet. |
| `telemetry_otlp_endpoint` | Where to send traces, e.g. `http://localhost:4318`. |
| `runner_memory_limit_mb`, `runner_cpu_factor`, `runner_file_limit_mb` | What one cell may consume (Step 11). |
| `limits_overrides` | The fair-use rules, e.g. `run=60/60` (Step 10). |

Register `<auth_public_url>/api/auth/callback/google` (and `.../github`) as the redirect
address of the OAuth app at each provider.

## What to know

* **TLS.** The container speaks plain HTTP. Put a reverse proxy in front (Caddy, nginx, a cloud
  load balancer) and set `auth_public_url` to the `https://` address.
* **More than one process** (`compose.scale.yaml` is a working example). What several processes
  need to share is shared: the database (migrations are safe when they start together) and,
  with `limits_store = database`, the fair-use allowances, so each person gets one allowance
  however many processes there are. Two things still live in the memory of the process that
  made them: **terminal sessions** and **closure analyses** (the id returned by an analysis). A
  request that reaches another process finds neither (404). So put the processes behind a proxy
  that keeps a browser on one of them (the example uses Caddy's `lb_policy cookie`), and do not
  use `uvicorn --workers` for a server whose users use the terminal: the kernel, not a proxy,
  would decide which worker gets each connection. All processes must be on one machine and
  share a local volume: SQLite is not for network file systems.
* **Cells are simulated unless Nix is installed.** `runner_mode = auto` uses the real
  `nix-instantiate` when it is on the `PATH` and the built-in simulation otherwise. The image
  does not contain Nix, so it runs simulated. To evaluate for real, build on an image that has
  Nix; the caps in `runner_*_limit*` then apply to it. Bash cells stay off unless
  `runner_bash_enabled` is set. When they are on, each runs under bubblewrap: its own
  namespaces, a read-only view of the system, an empty `/tmp`, no network, none of the
  server's files or processes (`docs/nix-studio/step-12.md` says what that does and does not
  protect against). If bubblewrap cannot work, bash cells do not run at all. A container
  needs its runtime to permit user namespaces for that (the default Docker profile does not;
  rootless Podman usually does); `GET /api/runner` shows `sandbox: unavailable` and the log
  says why. Demo accounts can never run bash cells.
* **Data.** Everything is in `/data/arche.sqlite3` (WAL mode: `-wal` and `-shm` files sit next
  to it). The schema is migrated when the server starts. Back it up while it runs with
  `sqlite3 /data/arche.sqlite3 ".backup '/data/backup.sqlite3'"`, not by copying the file.
* **Health.** `/health/live` answers whenever the process is up (the container's health check).
  `/health` lists every component and says `degraded` when one is.
* **Upgrades.** Replace the container; keep the volume. A migration that has shipped is never
  edited, only followed by the next one.
* **Demo accounts.** Anyone can start one, so starting one is rationed: three per client
  address, then one every ten minutes, and a limit for everyone together (`demo` and `demo.any`
  in `limits_overrides`). A demo account gets a smaller allowance than a member
  (`run.demo`, `terminal.demo`), cannot run bash cells, and ends after a day. To keep a demo
  private, set `auth_demo_password`. All of this counts *client addresses*, which is why
  `auth_trusted_proxies` matters behind a proxy.

## Seeing what it does

* **Metrics.** `GET /metrics` (Prometheus text format; set `telemetry_metrics_token` and have
  Prometheus send it as a bearer token). Requests by route template and status, request
  durations, cells by kind and outcome, fair-use decisions, accounts, the health of every
  component. Each process serves its own numbers, so scrape each one.
* **Traces.** Every request is a trace (it continues the caller's `traceparent`), and a cell
  run is a span inside it. Set `telemetry_otlp_endpoint` to send them to any OpenTelemetry
  collector (Jaeger, Tempo, Grafana, Honeycomb); lower `telemetry_trace_sample` for busy
  servers. Log lines written while a span is open carry its `trace_id`, so a line can be found
  from a trace and the other way round. `GET /health` shows whether the exporter is reaching
  its collector.
