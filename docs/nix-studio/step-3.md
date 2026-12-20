# Nix Studio, step 3: live output

Cells now report while they run. You watch output arrive line by line, stop a run by closing the
connection (and the process really dies), and run a whole notebook in order. Everything saved
in step 2 is saved the same way, at the end of the run.

```
POST /api/notebooks/{id}/cells/{cell}/run/stream   one cell, live
POST /api/notebooks/{id}/run/stream                every code cell, in order
POST /api/run/stream                               a one-off cell, live (the playground)
```

## What changed

```
nixstudio/runner/events.py        NEW  RunStarted, RunOutput, RunFinished (+ replay())
nixstudio/runner/…                     adapters gain run_live(request, limits, emit); the service
                                       gains stream(request) -> events
nixstudio/notebooks/events.py     NEW  CellStarted, CellOutput, CellFinished, CellSkipped, RunDone
nixstudio/notebooks/serialization.py NEW  JsonRowCodec: the JSON in the database's columns
nixstudio/notebooks/service.py         stream_cell(), stream_notebook()
nixstudio/api/sse.py              NEW  framing, keep-alive, errors, primed(): framework-free
nixstudio/api/streaming.py        NEW  the one place a framework response is made
nixstudio/api/notebook_routes.py, routes.py   the three routes above
```

`serialization.py` answers "where is notebooks' serialization": the row encoding used to be private
helpers inside `store.py`; it is now a `RowCodec` port with a JSON adapter, like logging,
settings and pool. The files people import and export are `formats/`, which is also serialization
but a bigger job (three formats), so it stays a package.

## Using it

The stream is server-sent events over a `POST`, so use `fetch` (not `EventSource`, which only does
`GET`) or `curl -N`:

```sh
B=localhost:8000/api
curl -N -X POST $B/run/stream -H 'content-type: application/json' \
  -d '{"kind": "bash", "code": "echo one; sleep 1; echo two >&2; echo three"}'
```

```
id: 1
event: started
data: {"runner":"subprocess"}

id: 2
event: output
data: {"stream":"stdout","text":"one\n"}
...
id: 5
event: finished
data: {"execution":{"runner":"subprocess","stdout":"one\nthree\n","stderr":"two\n","exit_code":0,...}}
```

In a browser:

```js
const controller = new AbortController();          // controller.abort() is the Stop button
const response = await fetch(`/api/notebooks/${nb}/run/stream`, { method: "POST", signal: controller.signal });
const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
// read frames: split on a blank line; "event:" is the type, "data:" is one line of JSON;
// lines starting with ":" are keep-alives and can be ignored.
```

### Events

| Event | Data | When |
|---|---|---|
| `started` | `cell_id`, `runner` | the cell has been admitted and is running |
| `output` | `cell_id`, `stream` (`stdout`/`stderr`), `text` | each chunk, as it is printed |
| `finished` | `cell_id`, `stored`, `cell` (as saved), `execution` | the cell ended (including a timeout) |
| `skipped` | `cell_id`, `reason` | notebook run: a cell that was not run |
| `done` | `ran`, `failed`, `skipped`, `stopped` | notebook run: always the last event |
| `error` | `status`, `detail` | the run failed after the stream opened; the stream ends |

The one-off `/run/stream` has no `cell_id` and no `cell`.

### Refusals are ordinary HTTP errors

Once a stream has started its status can no longer change, so everything that can refuse a run is
decided *before* the first byte: an empty or too large cell (422), a disabled kind (403), a full
queue (429 with `Retry-After`), no runner (503), an unknown notebook or cell (404), a markdown
cell (422). Only a failure that happens after the run began arrives as an `error` event.

### Stopping a run

Close the connection (`abort()`, or `Ctrl-C` on curl). The server cancels the run, the process
group is killed, the runner's slot is freed, and **nothing is saved**: the cell keeps its
previous output. A run that ends by itself (including by timeout) is saved as in step 2.

### Run all

`POST /notebooks/{id}/run/stream` takes an optional body:

| Field | Default | |
|---|---|---|
| `cells` | all code cells | only these ids (still in notebook order) |
| `stop_on_error` | `true` | after a failure or timeout, skip the rest (`skipped` events) |
| `timeout` | server default | seconds per cell |

Markdown cells are not run and produce no events. Each cell is a separate evaluation: cells do not
share bindings (as with `run`); a notebook-wide scope is not part of this step.
`stopped` in `done` is true only if a failure actually made it skip something.

## Keep-alive

When nothing happens for 15 seconds a `: keep-alive` comment is sent so proxies do not close an idle
connection. Behind nginx, the `X-Accel-Buffering: no` header (already set) turns off response
buffering; other proxies may need the same.

## How it works

- The runner service's `stream()` admits the cell (same concurrency and queue as `run`), starts the
  adapter through the pool, and forwards the adapter's output through a queue. Closing the stream
  cancels that task; the subprocess adapter's existing duty to kill its process group on
  cancellation does the rest.
- Output is decoded incrementally, so a character split across two reads is not mangled, and only
  output within `runner_max_output_bytes` is reported (the same bytes that end up in `finished`).
- An adapter that cannot stream (no `run_live`) still works: its output arrives at the end.
- The notebooks service wraps the runner's events, saves the finished run exactly as `run_cell` does
  (so a cell edited while it ran is reported with `stored: false`), and never changes the
  revision.

## Things to know

- **Starlette's `TestClient` buffers a whole response**, so it cannot show a disconnect. The
  disconnect-kills-the-process behaviour is tested against a real uvicorn in
  `tests/integration/test_stream_disconnect.py` (marker `e2e`).
- **No per-stream time limit beyond the cells' own.** A notebook run lasts at most (cells x timeout).
- **Not in this step:** the kernel adapter (it will be one more `Runner` adapter once your jupyenv
  kernels are ready) and a registry of derivations created in notebooks (it reads better after the
  closure view exists, step 4, which it would feed).
