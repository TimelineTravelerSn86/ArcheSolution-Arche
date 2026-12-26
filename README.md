# Arche, with Nix Studio

This repository contains two deliberately related projects:

- **Arche** is the reusable Python backend kernel: independent modules depend on contracts and
  are composed in one place. Its principles are executable checks, not just conventions
  (`docs/arche/principles.md`).
- **Nix Studio** is the application built on Arche and its end-to-end example: a learning
  workbench with Nix and shell notebooks, dependency-closure analysis, derivation diffs, a
  curated catalog, per-user Nix workspaces, a simulated NixOS terminal, and sign-in.

Arche is the library; Nix Studio is a separate application layer that exercises the kernel in a
substantial real-world composition. They share a repository so changes to the kernel can be
validated against a complete application, but Nix Studio's product features are not required to
use Arche. Arche takes its name from ἀρχή, the *first principle*: the design asks which few
principles a whole system can be derived from, and then **checks that the code obeys them**.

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
src/nixstudio/   the application: runner, scope, notebooks, nix, closure, diff, catalog, terminal, workspace, auth, api
docs/            nix-studio/step-1 ... step-13, arche/ (principles), deploy.md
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
