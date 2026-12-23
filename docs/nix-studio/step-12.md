# Step 12: what the server can be exposed to, and what it can tell you

## Why

Step 11 left four things in the way of running this in public: only one server process was
supported, nothing could be measured or traced, bash cells were confined only by resource caps,
and anyone could make as many demo accounts as they liked. This step takes them in turn. It also
corrects a mistake of Step 11, below.

## A correction to Step 11

Step 11 made code-running routes ask an API token for the `run` scope, but it found those routes
from a hand-written list, and the list missed two: running one notebook cell with live output
(`.../cells/{id}/run/stream`) and running a whole notebook (`.../run/stream`). A token with only
`write` could run code through them, and neither route was rate limited. Both now require `run`
and are rate limited (a whole notebook costs as much as five single runs). The test that guards
this no longer uses a list: it reads each route handler's source, finds the ones that call
something that executes code, and checks that every one asks for `run` and is rate limited, so a
new route that runs code cannot be forgotten.

## What was built

### Demo accounts are no longer a free-for-all

* Starting one is rationed per **client address** (3, then one per 10 minutes) and for all
  addresses together. The address comes from `X-Forwarded-For` only when the request arrives
  from a proxy listed in `auth_trusted_proxies`, and then from the right (an entry a client
  wrote itself is to the left of what our proxy appended). An IPv6 client is its `/64`. `unix`
  in the setting trusts a proxy that reaches the server over a unix socket.
* `auth_demo_password` makes demos private; wrong guesses are rationed like any other attempt.
* A demo account's run and terminal allowances are smaller (`run.demo`, `terminal.demo`).
* A demo account cannot run **bash** cells (the one kind of cell that is not confined by what it
  computes): such a cell is refused, and skipped when a whole notebook is run.

### Bash cells are sandboxed (`nixstudio.runner.sandbox`)

A bash cell runs under bubblewrap: new user, PID, IPC, UTS and network namespaces, a root file
system of only the system directories (read-only), an empty `/tmp`, a fresh `/proc` and `/dev`,
its own working folder, no capabilities, and death with the server. It cannot see the server's
data, `.env`, other processes or the network (`runner_sandbox_network` opens the last).

It is decided once, by trying it: if `bwrap` is missing or the kernel will not allow
unprivileged user namespaces, bash cells **do not run** (they are not silently run unconfined);
`runner_sandbox = none` is the explicit way to opt out. The state is in `GET /api/runner`
(`sandbox`) and in the log at start-up. Bubblewrap reports a child killed by a signal as
`128 + signal`; the resource-cap note on stderr understands that too.

What it is not: a virtual machine. It relies on the kernel's namespace isolation and applies no
system-call filter, so a kernel bug can still be an escape. Treat it as a strong layer, not as
permission to give strangers a shell.

### Metrics and traces (`arche.telemetry`)

A new extension, with no third-party library. **Metrics**: counters, gauges and histograms,
written in the Prometheus text format at `/metrics` (optional bearer token). **Traces**: spans
with W3C `traceparent` propagation, finished spans exported over OTLP/HTTP JSON (a bounded queue
and a background sender, so a slow collector loses spans, never requests). Request metrics are
labelled by *route template*, never by raw path.

| Proposition | Statement |
|---|---|
| 12.1 | A metric has a bounded number of label sets; the one that would exceed it is dropped and counted |
| 12.2 | Declaring a metric again with the same definition gives the same instrument; a different one is an error |
| 12.3 | In every histogram series the buckets are cumulative and the last equals the count |
| 12.4 | Within a trace every span's parent is in the same trace, and a child lies inside its parent in time |
| 12.5 | An unsampled span still carries the ids, so what is passed on says what the caller said |
| 12.6 | Recording a span never raises and never waits for the network |
| 12.7 | The labels of the request metrics come from a fixed vocabulary, so a client cannot create series by choosing URLs |
| 12.8 | However many processes share the database, the allowance admitted for one (rule, key) is what one process would admit |

The runner, the limiter and the account module report to it when it is there (they list it as an
optional connection, so nothing depends on it): cells by kind and outcome and how long they
took, fair-use decisions by rule, sign-ins, demo accounts and tokens, and how many accounts and
sessions exist. The host adds the health of every component as gauges. A cell is a span inside
the request that asked for it.

### More than one process

What was in the way, and what is done about it:

* **Starting together crashed.** Two processes starting at once both found a migration pending,
  and the second failed on "table already exists". The migration now checks, inside the
  transaction that holds the write lock, whether another process has applied it. (A test makes
  the interleaving certain instead of hoping to hit it.)
* **Each process gave out its own allowance.** `limits_store = database` keeps the allowances in
  the shared database, one short write transaction per decision (Proposition 12.8, tested with
  parallel connections). If the store fails, a process limits alone and `/health` says so.
* **Still per process: terminal sessions and closure analyses.** They live in the memory of the
  process that made them. The supported shape is therefore several processes on one machine
  behind a proxy that keeps a browser on one of them (`compose.scale.yaml` and `deploy/Caddyfile`).
  Sharing them for real means saving and restoring the whole simulated machine between requests,
  which is a step of its own.

## Decisions

* Fail closed: an unusable sandbox means no bash cells, not unconfined ones.
* Telemetry is built here rather than taking `prometheus_client` and `opentelemetry`: the part
  needed is small, it adds no dependency to a lock file, and its propositions are ours to test.
  Switching to the OpenTelemetry SDK later changes one module.
* Demo accounts stay available by default; the defaults are tight, not closed.

## After applying

```sh
uv lock                    # only if uv.lock has not already been updated
fmt && check
```

`arche.lock` is regenerated (new extension, new optional connections, new settings; two
modules were bumped to 0.3.0). The sandbox's real-isolation tests run only where `bwrap` works
(the dev shell now provides it on Linux); elsewhere they skip.

## Limits

* The sandbox needs Linux, `bwrap`, and a kernel that allows unprivileged user namespaces.
* Metrics are per process; with several processes scrape each one.
* The shared allowance store is for processes on one machine (SQLite). Several machines would
  want Redis, whose extension exists but is not wired to the limiter.
* The OTLP exporter sends JSON over HTTP; gRPC and protobuf are not implemented.

## Next step (13)

The browser app, or sharing terminal sessions, whichever the first real users ask for.
