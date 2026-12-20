# Arche & Nix Studio

**Arche** is a small kernel and a set of conventions for building a Python back-end from
independent modules that depend only on contracts and are wired in exactly one place.
**Nix Studio** is an application built on it: notebooks that run Nix and shell cells, a
dependency-closure analyser, a derivation-diff engine, a curated catalog, a simulated NixOS
terminal and sign-in. Arche takes its name from ἀρχή, the *first principle*: the design asks
which few principles a whole system can be derived from, and then **checks that the code obeys
them** (`docs/arche/principles.md`).

## Quick start

```sh
direnv allow                 # reproducible Nix dev shell (Python 3.14, uv, hooks)
devenv up                    # API on http://127.0.0.1:8000  (docs at /docs, health at /health)
check                        # lint, types, principle audit, unit tests (what CI runs)
```

## The seven principles, as commands

```sh
python -m arche check nixstudio.app:build_engine   # wire the system and audit P1-P7
python -m arche plan  nixstudio.app:build_engine --format mermaid
python -m arche lint  src/arche src/nixstudio --strict
python -m arche new   nixstudio.billing            # a module with the standard anatomy
python -m arche lock  nixstudio.app:build_engine   # write arche.lock: what this system is
python -m arche diff  old.lock arche.lock          # what changed, and does it break anything
python -m arche why   nixstudio.app:build_engine nixstudio.catalog arche.ext.database
python -m arche impact nixstudio.app:build_engine arche.ext.database   # what suffers if it fails
```

| | Principle |
|---|---|
| P1 | Depend on contracts, not on implementations |
| P2 | Every module has the same anatomy |
| P3 | Reserve, do not require |
| P4 | Compose in one place |
| P5 | Degrade, do not collapse |
| P6 | Be inspectable |
| P7 | Fail early and say why |

## Layout

```
src/arche/       the platform: core (kernel), engine (composition root), logging, settings,
                 pool, ext (database, redis), hosts (ASGI, FastAPI), audit, cli, scaffold
src/nixstudio/   the application: runner, notebooks, nix, closure, diff, catalog, terminal, auth, api
docs/            nix-studio/step-1 ... step-11, arche/ (principles), deploy.md
examples/        an optional extension (Redis) plugged into the same Engine
tests/           one directory per package
```

## Run it

```sh
devenv up                                   # development: http://127.0.0.1:8000/docs
docker compose up --build                   # one container, data in a volume (docs/deploy.md)
```

Programs sign in with an API token (`POST /api/auth/tokens` after signing in at a browser) and
send it as `Authorization: Bearer <token>`; see `docs/nix-studio/step-11.md`.
