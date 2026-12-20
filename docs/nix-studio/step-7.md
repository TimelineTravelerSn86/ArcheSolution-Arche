# Arche, step 7: the core, proved and enforced

Steps 1 to 6 built Nix Studio on Arche. This step goes back and hardens Arche itself, taking
the report's own future-work items for the core (#1 theorems as tests, #6 a module generator,
#7 a linear resolver) and adding what a production platform needs: contracts that are
checked, health that follows dependencies, a faster and observable start-up, and the
principles themselves as an executable audit. **Nothing changes unless you opt in**: with
default options the Engine behaves as before, and all existing tests are unchanged.

## What is new

```
src/arche/core/contracts.py     NEW  surface_of, strict_contract_of, conformance, Violation
src/arche/core/nixhash.py       NEW  nix_base32, compress_hash (moved out of arche.logging)
src/arche/engine/analysis.py    NEW  propagate (health along dependencies), critical_path
src/arche/engine/render.py      NEW  Plan -> Mermaid / Graphviz DOT
src/arche/engine/resolver.py         linear-time ordering, every cycle reported, waves
src/arche/engine/service.py          contracts=..., startup=..., durations, startup_profile()
src/arche/engine/models.py           Plan.waves/to_dict, LifecycleEvent.duration, StartupProfile,
                                     HealthReport.impact, ContractIssue
src/arche/audit.py              NEW  the seven principles as checks (static + live)
src/arche/cli.py, __main__.py   NEW  python -m arche check | plan | contracts | lint | new
src/arche/scaffold.py           NEW  write a module with the standard anatomy (+ its test)
src/arche/logging/api.py             LogApi.health(): degraded once records were dropped
docs/arche/principles.md        NEW  philosophy -> principle -> proof -> check -> test
tests/test_engine/test_engine_theorems.py   NEW  the theorems on random graphs
tests/test_engine/test_engine_lifecycle_v2.py  NEW
tests/test_core/test_core_contracts.py      NEW
tests/test_tools/                           NEW  audit, render, CLI, scaffold
```

## 1. Use it

```sh
uv run python -m arche check nixstudio.app:build_engine      # wire it, audit P1-P7
uv run python -m arche check nixstudio.app:build_engine --strict --json
uv run python -m arche plan  nixstudio.app:build_engine --format mermaid   # the wiring figure
uv run python -m arche contracts nixstudio.app:build_engine  # every protocol, both fingerprints
uv run python -m arche lint src/arche src/nixstudio --strict # source only, imports nothing
uv run python -m arche new nixstudio.billing                 # a module with the anatomy + a test
```

`check` exits 0 when no principle is broken, 1 when one is (2: it could not run). `devenv`
gets an `audit` command and `check` now includes it, so CI enforces the principles.

In code:

```python
engine = build_engine()  # unchanged
engine = standard(contracts="enforce", startup="concurrent")  # opt in

async with engine:
    engine.startup_profile()  # total, serial, critical path, speed-up
    (await engine.health()).to_dict()  # + "impact" when something is blocked
```

## 2. What to do on your side

1. `uv sync`, then `ruff format . && ruff check . && uv run mypy src && uv run pytest`.
   I could not run mypy or ruff here (see section 4); expect to fix a few annotations.
2. Run `uv run python -m arche check nixstudio.app:build_engine`. If it reports contract
   violations in the settings extension (the one I could not load), either fix the service or
   the protocol; until then the Engine only *warns*.
3. When `check` is green, switch your tests and CI to `contracts="enforce"`, so a service that
   stops honouring its protocol fails the build, not a request.
4. Try `startup="concurrent"` in staging. It helps when several extensions open connections
   (database, Redis, an HTTP client) in the same wave; `startup_profile()` shows the gain.

## 3. Compatibility

* `contract_of` and `Handle` are unchanged; every fingerprint in the report still holds.
* `arche.logging.naming` still exports `nix_base32` and `compress_hash`.
* `Plan`, `HealthReport` and `LifecycleEvent` only gained fields **with defaults**, so
  existing constructors and tests work. A healthy `/health` body is identical.
* `DependencyCycleError.cycle` is kept; `.cycles` is new.
* `Engine.start` on failure raises `LifecycleError("start", errors)`. With `startup="concurrent"`
  `errors` can list several failed extensions of one wave; sequentially it is still one.

## 4. How this was verified, and what was not

Verified in the sandbox that produced it (Python 3.12, standard library only, a small
stand-in for pytest): **1,775 tests pass** (1,702 before, plus 73 new). The same 7 tests fail
before and after (they need `redis` and `httpx`, which were not installed). The new resolver
was also compared with the original algorithm on 4,000 further random graphs.

**Not verified here:** Python 3.14 (the project's target), `mypy --strict`, `ruff`, the
settings extension and the FastAPI app (pydantic and fastapi were not installed), the
integration tests, a real Nix. The code uses only syntax that exists in 3.12 and 3.14, but
please run the suite once in your own environment before merging.

## 4b. Step 7.1: closing the four stated limits

```
src/arche/core/laws.py            NEW  @law, check_laws: behavioural promises of a protocol
src/arche/core/contracts.py            conformance(..., annotations=True); Violation.kind
src/arche/testing.py              NEW  assert_honours(...) and shake(...)
src/arche/audit.py                     dynamic imports, namespace audit, undeclared dependencies
src/arche/cli.py                       arche shake; arche check --laws
src/arche/core/ports.py                ModuleSpec.deferred (+ validation)
src/arche/engine/{models,resolver,analysis,service,render}.py
                                       Edge.deferred, Plan.full_waves, stop groups, reorder()
src/arche/logging/laws.py         NEW  the first laws (derived loggers are loggers)
src/nixstudio/*/api.py (7)             use-time dependencies declared (11 of 24 connections)
src/nixstudio/nix/offload.py           PoolProtocol import made type-only
tests/test_engine/test_engine_deferred.py, tests/test_tools/test_closed_limits.py   NEW
```

```sh
uv run python -m arche check nixstudio.app:build_engine --laws   # + behavioural laws
uv run python -m arche shake nixstudio.app:build_engine --runs 30 # hidden order dependencies
```

* In a module's tests, one line: `assert_honours(MyProtocol, service)` (shape, types, laws).
* Declare use-time dependencies only after reading `start()`:
  `ModuleSpec(..., optional=(Pool,), deferred=(Pool,))`.
* `shake` runs real start hooks. Use a throw-away database (`:memory:` or a temp directory).
* All additions are backward-compatible: new fields have defaults, `contracts="warn"` is still
  the default, and with `startup="sequential"` nothing changes.

## 5. The next step

**Step 8: validate against real Nix, and make search real.** These are the two limits of the
report that a reviewer will ask about first, and Arche can now support them cleanly:

1. *Real Nix.* Add a CI job that installs Nix and runs the subprocess runner and the `nix`
   wrapper against real packages; compare `closure` sizes with `nix path-info -rS`; read real
   `.drv` files in `diff`. The simulated paths stay for learners; the real ones get evidence.
2. *Search and storage.* SQLite FTS5 (in the standard library) behind a `SearchProtocol`
   replaces the case-sensitive scan; a pooled database adapter behind `DatabaseProtocol`.
   Each fits behind an existing contract, and `arche check` will tell you if one does not.
3. Then: broaden identity (e-mail links, scoped tokens, per-client rate limits), and the
   teaching content.
