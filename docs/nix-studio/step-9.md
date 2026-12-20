# Step 9: the system knows its own form

## Why

Steps 1 to 8 check a system at one moment. Nothing said what had changed between two versions. A
protocol could lose a parameter while every check stayed green, because provider and caller were
edited together. Other implementations, test fakes, scripts and configuration files then broke
later. Step 9 makes such a change visible in review and able to fail CI.

## Use it

```sh
uv run python -m arche lock nixstudio.app:build_engine            # write arche.lock, commit it
uv run python -m arche lock nixstudio.app:build_engine --check    # CI: fail if it is stale
uv run python -m arche lock nixstudio.app:build_engine --require-bumps
uv run python -m arche diff main.lock arche.lock                  # imports nothing
uv run python -m arche why nixstudio.app:build_engine nixstudio.catalog arche.ext.database
uv run python -m arche closure nixstudio.app:build_engine nixstudio.runner
uv run python -m arche impact nixstudio.app:build_engine arche.ext.database
```

| Level | Meaning | Examples |
|---|---|---|
| breaking | something that worked may stop working | member removed, a call now rejected, setting removed |
| added | something new, nothing lost | a new member or optional parameter |
| changed | worth a reviewer's eye | a default, a type, a different provider |

A breaking change also asks the extension that owns it for a higher version (before 1.0 the
minor number carries it).

## Core fixes made on the way

| Was | Now |
|---|---|
| `stop()` during `start()` reported "stopped", then everything started anyway | the stop waits, then stops |
| a cancelled `stop()` left the engine "stopping" with everything open | the stop finishes, then the cancellation is honoured |
| an `async` method served by a plain one (or the reverse) passed the contract check | reported |
| a method where the protocol promises a value passed | reported |
| an `async` law was never awaited, so it always passed | it runs |
| `bind=` for a protocol never asked for was ignored | `BindingError` |
| a protocol both required and optional was accepted | `ValueError` |
| one extension object registered twice was started twice | refused |
| `from ..other import service` escaped the audit | reported |
| messages logged during the log replay could overtake older ones | order kept |

**Behaviour changes to know:** the last six rows can turn a composition that used to start into
one that refuses to. Nix Studio wires and passes all of them.

## Limits

* Types are compared as written: a difference is `changed`, not judged.
* Behaviour behind a contract is invisible to the lock; that is what laws are for.
* Settings record defaults, never live values.
* A contract an extension serves on behalf of others (the settings extension serves every
  module's settings) is recorded as `serves`. It changes when those modules do, so it never asks
  the server for a new version.

## Next step (10)

Limits for a public deployment, because Nix Studio evaluates code that visitors type: per-client
rate limits and quotas on evaluation, then scoped API tokens.
