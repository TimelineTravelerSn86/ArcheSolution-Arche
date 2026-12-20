# Step 10: say no, fairly

## Why

A review of how a visitor can hurt Nix Studio found the runner already well confined: Nix runs
with `restrict-eval`, a timeout, an output cap, a clean environment, and a global limit on cells
in flight. What it lacked was fairness. One signed-in person could fill every slot and leave
nobody else any, and nothing in the core could say "not you, not now".

## What was built

`arche.limits` is an ordinary extension (standard anatomy, contract, laws, settings, health).

* A **rule** says how much (`capacity`, the burst) and how fast it comes back (`per_second`).
  A **key** says for whom. Each pair has one token bucket.
* `acquire` answers with a `Decision`: allowed or not, what is left, how long until the same
  request would be admitted. `enforce` raises `RateLimitedError` instead. A decision also
  speaks HTTP (`RateLimit-*`, `Retry-After`).
* The key table has a size limit. Buckets that have filled up again are forgotten first, and
  that loses nothing. Only forgetting one that is still short is counted as lossy and turns
  health `degraded`.
* An operator changes a rule without code: `limits_overrides = "run=60/60"` in `arche.toml`
  (60 requests a minute). A typo in a rule name is reported by health, a malformed value is
  refused when it is read.

Nix Studio charges the signed-in owner for `run` (cells, both endpoints, and notebook cells) and
`terminal` (command lines). A refusal is a `429` with `Retry-After`.

| Proposition | Statement |
|---|---|
| 10.1 | In any window of length t, the cost admitted is at most capacity + rate x t |
| 10.2 | A refusal takes nothing, and waiting for its `retry_after` is enough |
| 10.3 | The table never exceeds `max_keys`, and forgetting a full bucket loses nothing |

`tests/test_limits/test_limits_service.py` checks 10.1 by simulation over every pair of
admissions, and 10.3 by comparing against a limiter with an unbounded table.

## Also in this step

* `mypy` could not run at all: `src/arche` has no `__init__.py`, so every file was seen under
  two names. `pyproject.toml` now says where the packages start.
* Dogfooding `arche lock` on this very change showed that a module's settings contract was being
  attributed to `arche.settings`, which asked for a new version of it for every module added.
  `arche.lock` now records such contracts as `serves`, and the lock format is 2.

* `mypy` ran for the first time and reported 75 findings. They had a few root causes, all fixed:
  the engine's `ExtensionProtocol.spec` (now a read-only property, so a class attribute fits),
  the `responses=` tables of the routes (a `dict` is invariant), `**fields` forwarded to a
  logger or to `Health`, async generators declared as `AsyncIterator`, and a few one-offs.
  The scaffold no longer writes a redundant `cast`.
* A latent race: when both sources of a diff failed, the error reported depended on which load
  finished first. The first source's error is now always the one reported.

## After applying

`arche lock nixstudio.app:build_engine` replaces the old lock (it says so). Review the new one:
it adds `arche.limits`, three settings, and `LimitsSettings`.

## Limits

* In open mode (nobody has to sign in) every visitor is the same owner, so they share one
  allowance. Sign-in is what makes the limit per person.
* A runaway expression can still use a lot of memory: the child process has a timeout but no
  memory cap yet.

## Next step (11)

Resource caps for evaluation (memory and CPU per cell), then scoped API tokens.
