# Nix Studio, step 2: notebooks

Notebooks of markdown, Nix and bash cells that you can create, edit, run, search, import and
export, stored in sqlite. Running a stored cell saves its output next to it.

```
POST /api/notebooks  ->  NotebookService  ->  NotebookStore (sqlite)  ->  DatabaseProtocol
POST .../cells/{id}/run  ->  NotebookService  ->  RunnerProtocol (step 1)  ->  saved with the cell
```

## Layout

```
src/arche/ext/database/     NEW  a sqlite database as an engine extension: one guarded connection,
                                 transactions, migrations. Knows nothing about notebooks.
src/nixstudio/notebooks/    NEW  the notebooks module, same anatomy as every other module:
  protocols.py                   NotebooksProtocol (what others use), NotebookStore (storage port),
                                 NotebookFormat (file-format port), NotebooksSettings
  properties.py                  the 13 reserved notebooks_* settings
  models.py / errors.py          plain dataclasses, domain errors
  validation.py                  every rule (titles, tags, sizes, ids), read live from settings
  service.py                     what a notebook *means*: ownership, revisions, running, import
  store.py + migrations.py       the sqlite adapter and its schema
  formats/                       ipynb.py, native.py (JSON), nixfile.py (.nix text)
  api.py                         NotebooksApi: requires the database, may use the runner
src/nixstudio/api/          notebook_routes.py, support.py, deps.py, handlers.py (new);
                            errors.py, schemas.py (extended)
src/nixstudio/app.py        build_engine() now also uses DatabaseApi and NotebooksApi
```

## 1. What to do on your side

Nothing new to install: sqlite is in Python's standard library.

- **`.gitignore`**: add `state/`. The notebooks database (`state/arche.sqlite3`) lives there next
  to the settings database, and it is your data.
- **`pyproject.toml`**: your wheel line is `packages = ["src/nixstudio"]`; it should be
  `["src/arche", "src/nixstudio"]` or a built wheel will not contain arche.
- **Run `ruff format`** once. I could not run ruff here, so some test lines are longer than 100
  columns.

Then, as in step 1:

```sh
uv run uvicorn nixstudio.app:create_app --factory --reload
```

Optional, in `arche.toml` (these are the exact section names; `[db] path` is `db_path`):

```toml
[db]
path = "state/nixstudio.sqlite3"   # default: state/arche.sqlite3

[runner]
bash_enabled = true                # real bash cells (see step 1's safety notes)

[notebooks]
max_cells = 500
```

## 2. Try it

```sh
B=localhost:8000/api

# create a notebook with three cells
curl -s $B/notebooks -H 'content-type: application/json' -d '{
  "title": "Learning let", "tags": ["nix", "basics"],
  "cells": [
    {"kind": "markdown", "source": "# let ... in"},
    {"kind": "nix",      "source": "let x = 2; in x * 21"},
    {"kind": "bash",     "source": "echo hello"}]}' | tee /tmp/nb.json | jq '{id, revision}'

NB=$(jq -r .id /tmp/nb.json); CELL=$(jq -r '.cells[1].id' /tmp/nb.json)

# run the Nix cell: the output is saved with it
curl -s -X POST $B/notebooks/$NB/cells/$CELL/run | jq '{stored, out: .execution.stdout, n: .cell.execution_count}'

# search everything, then export as a Jupyter notebook
curl -s "$B/search?q=let" | jq
curl -s "$B/notebooks/$NB/export?format=ipynb" -o learning.ipynb

# import an existing notebook or .nix file as the raw body
curl -s --data-binary @learning.ipynb "$B/notebooks/import/raw?filename=learning.ipynb" | jq .notebook.title
```

The interactive docs at `/docs` list every route with its fields.

## 3. The API

Everything is under `/api`. Every notebook belongs to an owner; until sign-in exists (step 6)
there is one built-in user, `demo`, supplied by a single function (`api/deps.py`), so real
auth later replaces only that function. A notebook of another owner answers 404.

| Method and path | Does |
|---|---|
| `GET /notebooks` | list: `tag`, `q` (words in the title), `order` (`updated`, `created`, `title`), `limit`, `offset` |
| `POST /notebooks` | create, optionally with cells (201) |
| `POST /notebooks/import` | import from a JSON body `{content, format?, filename?, title?}` (201) |
| `POST /notebooks/import/raw` | import from the raw request body; `?filename=&format=&title=` (201) |
| `GET /notebooks/{id}` | the notebook with all cells and saved outputs |
| `PATCH /notebooks/{id}` | change title, tags (replaces all), metadata |
| `DELETE /notebooks/{id}` | delete (204) |
| `POST /notebooks/{id}/duplicate` | copy, outputs included (201) |
| `GET /notebooks/{id}/export?format=` | download as `ipynb` (default), `json` or `nix` |
| `DELETE /notebooks/{id}/outputs` | clear every saved output |
| `POST /notebooks/{id}/cells` | add a cell; `index` to insert (201) |
| `PATCH /notebooks/{id}/cells/{cell}` | edit kind, source, mode, json_output, metadata |
| `DELETE /notebooks/{id}/cells/{cell}` | delete a cell |
| `POST /notebooks/{id}/cells/{cell}/move` | `{index}` |
| `POST /notebooks/{id}/cells/{cell}/run` | run it and save the output; optional `{timeout}` |
| `DELETE /notebooks/{id}/cells/{cell}/outputs` | clear one cell's output |
| `GET /tags` | every tag with its notebook count |
| `GET /search` | `q` (every word must match), `tag`, `kind`, `limit`: titles, tags and cell text |
| `GET /formats` | the import/export formats |

| Status | Means |
|---|---|
| 404 | no such notebook or cell (also: it is someone else's) |
| 409 | stale `revision` (see below); `X-Current-Revision` says the current one |
| 413 | a limit: too many cells or notebooks, a cell or file too large |
| 422 | invalid input (empty title, bad kind, bad index, unreadable file, nothing to search for) |
| 429 / 503 | too many cells running (retry) / no runner connected, database or pool unavailable |

### Revisions: editing without overwriting each other

Every change to a notebook's content (title, tags, cells, their order) raises its `revision`.
Send the revision you last read as `revision` in the body (as a query parameter for `DELETE`)
and a stale edit is refused with 409 instead of silently overwriting someone else's. Omit it
to skip the check.

Saving the output of a run does **not** change the revision: running cells never conflicts with
editing them. If a cell is edited or deleted while it runs, the result comes back with
`"stored": false` and nothing is saved, so an output is never shown beside code that did not
produce it.

## 4. Formats

| Format | Use it for | Keeps |
|---|---|---|
| `ipynb` | Jupyter, VS Code, GitHub, your existing notebooks | cells, ids, text outputs, execution counts, run telemetry, title and tags (in `metadata.nixstudio`) |
| `json` | Nix Studio's own backup | everything |
| `nix` | plain text in an editor and in git; `# %%` markers between cells | kinds, sources, modes, title, tags (no outputs) |

Importing detects the format (an explicit `format`, then the file name, then the content). A
`.nix` file with no markers becomes one Nix cell, so any existing Nix file imports.
Notebooks in other languages import with their code kept as fenced markdown blocks and a
warning, never mislabelled as Nix. Only text outputs are kept; images are dropped with a warning.
`nbformat` 3 is refused with instructions.

Nix and bash cells are `code` cells with `metadata.nixstudio.kind`. A `%%bash` first line is
understood on import. When your jupyenv Nix and Bash kernels are ready they become another
`Runner` adapter and nothing here changes.

## 5. Settings

Database (read once at start; a new file needs a restart):

| Key | Default | Meaning |
|---|---|---|
| `db_path` | `state/arche.sqlite3` | The sqlite file (its folder is created). `:memory:` gives a private database that disappears at shutdown. |
| `db_busy_timeout` | `5.0` | Seconds to wait when another process holds the file locked. |
| `db_wal` | `True` | Write-ahead logging for file databases. |
| `db_foreign_keys` | `True` | Enforce FOREIGN KEY constraints. |
| `db_auto_migrate` | `True` | Apply pending migrations at start-up. If false, start-up fails while any are pending. |

Notebooks (all read live: `settings.set(...)` applies to the next request):

| Key | Default | Meaning |
|---|---|---|
| `notebooks_max_notebooks` | `1000` | Notebooks one owner may have. |
| `notebooks_max_cells` | `500` | Cells one notebook may have. |
| `notebooks_max_cell_bytes` | `262144` | Largest single cell (UTF-8 bytes). |
| `notebooks_max_notebook_bytes` | `5242880` | Largest notebook, counting every cell's source. |
| `notebooks_max_import_bytes` | `5242880` | Largest file accepted for import. |
| `notebooks_max_metadata_bytes` | `65536` | Largest metadata object on a notebook or a cell. |
| `notebooks_max_title_length` | `200` | Longest notebook title (characters). |
| `notebooks_max_tags` | `20` | Tags on one notebook. |
| `notebooks_max_tag_length` | `40` | Longest tag (characters). |
| `notebooks_max_output_bytes` | `262144` | Output kept per stream when a run is saved (the rest is cut). |
| `notebooks_default_page_size` | `50` | Notebooks per page when none is asked. |
| `notebooks_max_page_size` | `200` | Most notebooks (or search hits) per call. |
| `notebooks_store_outputs` | `True` | Save each run's output and telemetry with its cell. |

## 6. How it plugs into arche

- `DatabaseApi` provides `DatabaseProtocol`. `NotebooksApi` **requires** it, so the engine starts
  the database first. When connected, `NotebooksApi` hands its migrations to the database
  (`register_migrations`), which applies them at start: by the time notebooks starts, its tables
  exist. The migration runner refuses edited migrations, out-of-order versions, and a
  database newer than the code.
- The runner is *optional* for notebooks: without it everything works except running a stored cell.
- Storage and formats are ports: `NotebooksApi(store_factory=...)` swaps the sqlite adapter,
  `NotebooksApi(formats=[...])` the formats (the last one is the catch-all). The service never
  imports sqlite.
- The service runs each unit of work on the pool's thread lane through `database.run`, so sqlite
  never blocks uvicorn's event loop.
- `/health` now shows the database (latency, schema versions, pending migrations) and the notebooks
  (counts, whether cells can run).

## 7. Things to know

- **One connection, one lock.** Calls to the database are serialised. That is correct and plenty
  for one person's workbench, and it is behind `DatabaseProtocol` so a pooled or Postgres adapter
  can replace it later without touching the modules that use it.
- **Search is a scan, not an index.** It uses `LIKE`: case-insensitive for ASCII letters only
  (so `É` does not match `é`). Fine at personal scale; a full-text adapter fits behind
  `NotebookStore.search`.
- **`to_bool` is lenient** (existing behaviour of every module): `ARCHE_NOTEBOOKS_STORE_OUTPUTS=flase`
  is read as false, not rejected.
- **A second database needs its own settings object and a `bind=`** wherever something requires
  `DatabaseProtocol` (the engine says so if you forget).
- **Real execution is still not a sandbox** (step 1): a stored cell runs as your user.
- **The `.nix` format:** a Nix line that starts with `# %%` gets an extra space on export so it cannot
  be mistaken for a cell marker.

## 8. What was verified

See the hand-off message. In short: the framework-free code and the route logic are tested for
real; `tests/test_nixstudio/test_app_fastapi_notebooks.py` is the first real check of the HTTP
layer through FastAPI and runs once `uv sync` has installed fastapi and httpx.
