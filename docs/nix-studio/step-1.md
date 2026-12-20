# Nix Studio, step 1: the walking skeleton

One real cell, end to end: `POST /api/run` -> request id and access log -> runner service
(limits, admission, bash switch) -> pool -> subprocess (real Nix) or the simulated runner.

## Layout

```
src/arche/hosts/        host adapters: asgi.py + health.py (no framework), fastapi.py (needs FastAPI)
src/nixstudio/          the application (arche never imports it)
  app.py                build_engine() and create_app(): the one place that says what Nix Studio is made of
  runner/               the Runner port, service, simulated + subprocess adapters, RunnerApi extension
  api/                  errors.py (framework-free), schemas.py, routes.py
```

## 1. Edit `pyproject.toml`

```toml
[dependency-groups]
dev = ["pytest", "pytest-cov", "pytest-asyncio", "mypy", "httpx"]     # + httpx (FastAPI's TestClient)

[tool.hatch.build.targets.wheel]
packages = ["src/arche", "src/nixstudio"]                              # was src/archesolution_arche
```

`fastapi` and `uvicorn` are already in the `api` extra. devenv syncs all extras and groups, so
re-enter the shell (or run `uv sync --all-extras --all-groups`) to install them.

## 2. Edit `nix/devenv/processes.nix` (the `api` process)

```nix
exec = "uv run uvicorn nixstudio.app:create_app --factory --reload --host 127.0.0.1 --port 8000";
```

(It used to launch `archesolution_arche.api.main:app`.) The readiness probe on `/health` already
matches the route the adapter provides.

## 3. Run it

```sh
uv run uvicorn nixstudio.app:create_app --factory --reload      # or: devenv up
curl -s localhost:8000/health | jq
curl -s localhost:8000/api/run -H 'content-type: application/json' \
     -d '{"code": "let x = 2; in x * 21"}' | jq
```

Interactive docs: http://localhost:8000/docs

## Settings (all `runner_*`, set in `arche.toml` under `[runner]`, or as `ARCHE_RUNNER_*`)

| key | default | meaning |
|---|---|---|
| `runner_mode` | `auto` | `auto` = real Nix if installed, else simulated; `simulated`; `subprocess` (requires Nix) |
| `runner_timeout` / `runner_max_timeout` | 10 / 60 | seconds per cell / the most a request may ask for |
| `runner_max_code_bytes` | 65536 | largest cell accepted |
| `runner_max_output_bytes` | 262144 | output kept per stream |
| `runner_concurrency` / `runner_queue_size` | 4 / 16 | cells at once / cells allowed to wait (read at first use / live) |
| `runner_nix_instantiate` / `runner_nix_args` | `nix-instantiate` / `--option restrict-eval true` | the program and its extra arguments |
| `runner_bash_enabled` | `false` | run bash cells for real (otherwise they are only ever simulated) |

## Safety, plainly

A cell is arbitrary code. What the subprocess adapter does: allow-listed environment (no secrets),
empty throw-away working directory and HOME, own process group killed on timeout/cancel, output
caps, `restrict-eval` for Nix. What it does not do: sandbox. A real bash cell can do anything the
server's user can, so it is off by default. Do not expose real execution to the internet without
a real sandbox (containers, bubblewrap, a VM); use `runner_mode = "simulated"` for a public demo.

## Tests

```sh
uv run pytest tests/test_hosts tests/test_nixstudio
```

`tests/test_nixstudio/test_app_fastapi.py` is the one that runs the whole app through real
FastAPI; it is skipped when `fastapi` or `httpx` is not installed.
