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
| `runner_memory_limit_mb`, `runner_cpu_factor`, `runner_file_limit_mb` | What one cell may consume (Step 11). |
| `limits_overrides` | The fair-use rules, e.g. `run=60/60` (Step 10). |

Register `<auth_public_url>/api/auth/callback/google` (and `.../github`) as the redirect
address of the OAuth app at each provider.

## What to know

* **TLS.** The container speaks plain HTTP. Put a reverse proxy in front (Caddy, nginx, a cloud
  load balancer) and set `auth_public_url` to the `https://` address.
* **One process.** Terminal sessions and the rate-limit counters are in memory, so a second
  process would split them (every person would get double the allowance, and a terminal session
  would exist in only one of them). Scale up, not out, until that changes.
* **Cells are simulated unless Nix is installed.** `runner_mode = auto` uses the real
  `nix-instantiate` when it is on the `PATH` and the built-in simulation otherwise. The image
  does not contain Nix, so it runs simulated. To evaluate for real, build on an image that has
  Nix; the caps in `runner_*_limit*` then apply to it. Bash cells stay off unless
  `runner_bash_enabled` is set, and should only be turned on where everyone who can sign in is
  trusted: they are not sandboxed beyond the resource caps.
* **Data.** Everything is in `/data/arche.sqlite3` (WAL mode: `-wal` and `-shm` files sit next
  to it). The schema is migrated when the server starts. Back it up while it runs with
  `sqlite3 /data/arche.sqlite3 ".backup '/data/backup.sqlite3'"`, not by copying the file.
* **Health.** `/health/live` answers whenever the process is up (the container's health check).
  `/health` lists every component and says `degraded` when one is.
* **Upgrades.** Replace the container; keep the volume. A migration that has shipped is never
  edited, only followed by the next one.
