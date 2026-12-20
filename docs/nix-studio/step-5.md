# Nix Studio, step 5: the curated catalog and the simulated terminal

Two things a learner can start with, even on a machine with no Nix:

* a **catalog** of curated, runnable examples of derivations that goes into a notebook in one
  call (a new notebook, or inserted into an existing one);
* a **simulated NixOS terminal**: type `nix-env -iA nixos.hello`, `nix-shell -p cowsay`,
  `nix path-info -r nixpkgs#hello` or `sudo nixos-rebuild switch` and get the answers a real
  machine would give, from a machine that exists only in memory.

```
GET  /api/catalog, /api/catalog/{id}          browse and read the curated entries
POST /api/catalog/{id}/inject                 put an entry into a notebook (one step)
POST /api/terminal/sessions                   open a simulated machine
POST /api/terminal/sessions/{id}/exec         run one command line in it
```

## What was added

```
nixstudio/catalog/        NEW  curated entries, search, injection into notebooks
  builtin.py                   the 13 entries that ship, and the source that serves them
  service.py                   validation, search, injection (through NotebooksProtocol)
  scripts.py                   what the catalog teaches the simulated runner
nixstudio/terminal/       NEW  the simulated NixOS terminal
  shell/                       the shell language: lexer, expansion, parser (no Nix in here)
  interpreter.py               runs a line: ; && || | > >> $VAR $(...), finds each command
  commands/                    one module per family: coreutils, filters, nixenv, nixshell,
                               nixstore, nixeval, nixcli (the `nix` command), nixos
  machine.py                   the state of one machine: files, profile, system, shells, store
  universe.py                  the simulated nixpkgs: 30 packages and their closures
  vfs.py, nixos_config.py      the in-memory file system; the reader of configuration.nix
  service.py                   sessions: limits, expiry, one command at a time
nixstudio/notebooks/      add_cells(): several cells in one transaction (new, used by inject)
nixstudio/runner/api.py   RunnerApi(scripts=...): teach the simulated runner more answers
nixstudio/api/            catalog_routes.py, terminal_routes.py (new); errors, schemas, support
nixstudio/app.py          build_engine() now also uses CatalogApi and TerminalApi
```

Both new modules have the usual anatomy (`_meta`, `errors`, `models`, `properties`,
`protocols`, `service`, `api`) and plug in the usual way: everything they use is optional, so
each works with the others missing.

## 1. What to do on your side

Nothing to install. Add the two new modules' tests to your usual run:

```sh
uv run pytest tests/test_nixstudio
uv run ruff format .     # once: I could not run ruff here, so formatting is by hand
uv run mypy src          # likewise not run here; see "What was verified"
```

No settings are required. Optional, in `arche.toml`:

```toml
[catalog]
new_notebook_tag = ""        # do not tag notebooks made from entries

[terminal]
max_sessions = 4
eval_enabled = false         # `nix eval` and `nix repl` say they are unavailable
```

## 2. Try it

```sh
B=localhost:8000/api

# the catalog: browse, read, put into a notebook, run
curl -s "$B/catalog?level=beginner" | jq '.items[] | {id, title, needs}'
curl -s $B/catalog/names-and-versions | jq '.cells[] | {kind, source, expected}'
NB=$(curl -s -X POST $B/catalog/names-and-versions/inject | tee /tmp/inj.json | jq -r .notebook_id)
CELL=$(jq -r '[.cells[] | select(.kind == "nix")][0].id' /tmp/inj.json)
curl -s -X POST $B/notebooks/$NB/cells/$CELL/run | jq .execution.stdout

# add another entry to the same notebook, at the top, refusing if it changed meanwhile
curl -s $B/catalog/hashing/inject -H 'content-type: application/json' \
  -d "{\"notebook_id\": \"$NB\", \"index\": 0, \"revision\": 1}" | jq '{created, revision}'

# the terminal
SID=$(curl -s -X POST $B/terminal/sessions | jq -r .id)
run() { curl -s $B/terminal/sessions/$SID/exec -H 'content-type: application/json' \
          -d "$(jq -n --arg line "$1" '{line: $line}')" | jq -r '.stdout, .stderr, .prompt'; }
run 'nix-env -iA nixos.hello && hello'
run 'nix-shell -p cowsay'          # the prompt changes to [nix-shell:~]$
run 'cowsay moo'
run 'nix path-info -rS nixpkgs#hello | head -n 3'
run 'echo $(whoami)@$(hostname) | wc -c'
```

The interactive docs at `/docs` list every route with its fields.

## 3. The catalog

### The entries

Each entry is an explanation and a few cells that belong together, and every cell is
self-contained (cells of a notebook do not share bindings). `pure` entries need only Nix, so they
run even where evaluation may not read files outside Nix's search path; `nixpkgs` entries import
`<nixpkgs>`.

| Entry | Level | Needs | Cells | Leads into |
|---|---|---|---|---|
| `first-derivation` | beginner | pure | 4 | |
| `derivation-value` | beginner | pure | 2 | |
| `names-and-versions` | beginner | pure | 5 | (the version order the diff view uses) |
| `hashing` | beginner | pure | 3 | |
| `run-command` | beginner | nixpkgs | 2 | |
| `build-dependencies` | intermediate | pure | 4 | |
| `multiple-outputs` | intermediate | pure | 3 | |
| `fixed-output` | intermediate | pure | 2 | |
| `why-builds-differ` | intermediate | pure | 3 | diff: `sample:hello` vs `sample:hello-patched` |
| `stdenv-mkderivation` | intermediate | nixpkgs | 2 | |
| `dev-shell` | intermediate | nixpkgs | 2 | the terminal's `nix-shell -p` |
| `mini-mkderivation` | advanced | pure | 2 | |
| `override-attrs` | advanced | nixpkgs | 2 | closure `sample:hello`, diff as above |

### Working with no Nix

Evaluations that print the same thing on every machine carry an `expected` output (ten of
them). They are documentation for the learner, and the catalog also teaches them to the simulated
runner, so an injected entry runs end to end with no Nix: its evaluations answer exactly what
real Nix prints, and its derivation cells answer with a stand-in `.drv` path. Cells that print a
store hash carry no `expected` (it depends on the whole recipe, and a made-up one would mislead).

### The API

| Method and path | Does |
|---|---|
| `GET /catalog` | `q` (every word must appear), `tag`, `level`, `needs`, `limit`, `offset`; easiest first |
| `GET /catalog/tags` | every tag with its count |
| `GET /catalog/status` | entries, tags, whether injecting is available |
| `GET /catalog/{id}` | the entry with its cells; `closure` and `diff` are `path` values for the closure and diff routes |
| `POST /catalog/{id}/inject` | put it into a notebook (201); body `{notebook_id?, index?, revision?, title?}` |

**Injecting** is one all-or-nothing step. Without `notebook_id`, a new notebook is made (named
`title`, default the entry's title; tagged with the entry's tags plus `catalog`). With one, the
entry's cells are inserted at `index` (default: the end) and the notebook's revision goes up
**once**, so a `revision` check protects the whole insertion. If anything fails (a limit, a stale
revision, an unknown notebook) nothing is added. Every injected cell records where it came from
in `metadata.catalog` (`{"entry": "hashing", "part": 0}`), which survives export and import as
`ipynb` or `json`. The answer is `{entry, created, notebook_id, revision, cells}`.

| Status | Means |
|---|---|
| 404 | no such entry, or no such notebook (also: it is someone else's) |
| 409 | stale `revision`; `X-Current-Revision` says the current one |
| 413 | the entry would exceed a notebook limit (cells, bytes) |
| 422 | an unknown `level`/`needs`, a bad page, or options that do not fit (a `title` for an existing notebook; `index` or `revision` for a new one) |
| 503 | no notebooks module is connected |

### Settings

| Key | Default | Meaning |
|---|---|---|
| `catalog_default_page_size` | `20` | Entries per page when none is asked. |
| `catalog_max_page_size` | `100` | Most entries per call. |
| `catalog_new_notebook_tag` | `'catalog'` | Tag added to a notebook created from an entry (empty = none). |
| `catalog_provenance` | `True` | Record the entry in each injected cell's metadata. |

### Adding entries

Entries are data. A `CatalogSource` (a `name` and `entries()`) supplies them; the built-in one is
a Python module. `CatalogApi(sources=[...])` replaces it. Every entry is checked when the service
is built, so a mistake in curated content fails at start-up: ids and tags are lowercase words
joined by dashes, an entry has at least one runnable cell, `expected` is allowed only on
evaluations, a `pure` entry must not import `<nixpkgs>` and a `nixpkgs` one must, `related` must
name real entries, and the same id in two sources is refused.

## 4. The terminal

### What a session is

A session is **one machine that exists only in memory**: a file system, the user's profile with
its generations, the system configuration with its generations, nested `nix-shell`s, the store
paths that have been fetched, shell variables, and a virtual clock that advances a minute each
time it is read (so the same commands always give the same answers). Sessions are owned (like
notebooks), expire after `terminal_session_ttl` seconds idle, are gone on restart, and run **one
command at a time** (a second one gets 409 instead of queueing behind a slow evaluation).

### The shell

Quotes (`'...'`, `"..."`, backslash), comments, `;` `&&` `||`, pipes, `>` and `>>`, `$VAR`,
`${VAR}`, `$?`, `$(command)` (nested to three levels), `~`, `NAME=value` and `NAME=value
command`. Redirecting to `/dev/null` throws the output away (there is no real `/dev`). Not
supported, and refused with a message rather than misread: `&`, `<`, here-documents, backticks
and globs (`*`, `?`, `[`: name the files, or quote the text). A mistake in the line (an unknown command, a syntax error, a failing
`nix-env`) is **output with an exit code**, as in a real terminal, never an HTTP error.

### The commands (36)

| Family | Commands |
|---|---|
| shell | `cat cd echo env exit export false help history hostname ls mkdir printenv pwd readlink rm sudo touch true uname unset which whoami` |
| text | `grep head sort tail wc` (`grep` matches fixed text, never a regular expression) |
| nix | `nix-env`, `nix-shell`, `nix-build`, `nix-instantiate`, and `nix` with `search`, `run`, `shell`, `path-info`, `why-depends`, `build`, `eval`, `repl` |
| nixos | `nixos-version`, `nixos-rebuild` (`switch test boot build dry-build list-generations`, `--rollback`; needs `sudo`), `systemctl status` / `is-active` |

`help` lists them and `help <name>` shows a command's usage; `GET /terminal/commands` returns
the same list as data. What the interesting ones do:

* **`nix-env`**: `-iA nixos.hello` fetches the package and what it needs (printed on standard
  error the way Nix does), makes a new generation, and puts the program on your PATH. `-q`,
  `-qa [pattern]`, `-qaP`, `-e`, `--list-generations`, `--rollback`, `-G n`.
* **`nix-shell -p a b`** changes the prompt to `[nix-shell:~]$` and the PATH until `exit`;
  `--run 'cmd'` runs one command inside and leaves. `nix shell nixpkgs#a -c cmd` and
  `nix run nixpkgs#hello -- args` likewise. Things already in the store are not fetched again.
* **`nix path-info [-r] [-s] [-S] [-h] nixpkgs#hello`** and **`nix why-depends A B`** read the
  same closures as the closure view: `nix path-info -r nixpkgs#hello` prints exactly the paths of
  `sample:hello`, `-S` the same closure sizes. Store paths, `$(which hello)` and `./result` work
  as arguments too.
* **`nix-build '<nixpkgs>' -A hello`** and `nix build nixpkgs#hello` link `result` in the
  current directory; `readlink result`, `ls result/bin` and `./result/bin/hello` work.
* **`nix eval --expr`, `nix-instantiate [--eval] -E`, `nix repl`** are the only commands that
  reach beyond the simulation: the expression goes to the runner, with all of its limits. In the
  REPL, `x = 2` binds a variable and every other line is evaluated with the bindings added
  (`let x = (2); in (...)`); `:q` leaves, `:?` helps. Files written in the session can be
  evaluated too (`nix-instantiate --eval e.nix`).
* **`nixos-rebuild`** reads `/etc/nixos/configuration.nix` (writable by your user here: edit it
  with `echo '...' >> /etc/nixos/configuration.nix`). It looks for `environment.systemPackages`,
  `services.<name>.enable = true;` (`nginx`, `openssh`, `postgresql`, `tailscale`) and
  `networking.hostName`; a changed file makes a new generation, packages appear on the PATH,
  services start (`systemctl status nginx`), the host name changes, and mistakes are reported
  (`undefined variable 'x'`, an unknown service) without changing anything.

### The API

| Method and path | Does |
|---|---|
| `POST /terminal/sessions` | open a session (201); optional body `{hostname}` |
| `GET /terminal/sessions` | your open sessions, oldest first |
| `GET /terminal/sessions/{id}` | the session: prompt, directory, mode (`shell`, `nix-shell`, `repl`) |
| `POST /terminal/sessions/{id}/exec` | `{line}` → `{stdout, stderr, exit_code, ok, prompt, cwd, duration_ms, truncated, ended}` |
| `GET /terminal/sessions/{id}/history` | command lines, oldest first, with exit codes; `limit` |
| `DELETE /terminal/sessions/{id}` | close (204) |
| `GET /terminal/commands`, `/terminal/status` | the commands; sessions, packages, whether evaluation is available |

`prompt` is what to show next (it changes inside `nix-shell` and `nix repl`). `ended` is true
after `exit` at the top level: the session is gone.

| Status | Means |
|---|---|
| 404 | no such session (it may have expired, or be someone else's) |
| 409 | a command is still running in that session |
| 422 | the line is not text, contains a NUL, or is longer than `terminal_max_line_bytes`; or the host name asked for is not text or not a plain name (1 to 32 letters, digits, `-` or `_`) |
| 429 | too many sessions are open |

### Safety, plainly

Everything a session does is simulated and runs nothing on the host: the file system, the
packages, the generations and the services are Python data in memory, and the commands are
Python functions, not processes. The three exceptions go through the runner (`nix eval`,
`nix-instantiate`, `nix repl`) and so get the runner's limits and policy (size, time,
`restrict-eval`, the simulated mode when Nix is absent); `terminal_eval_enabled = false` switches
them off. Everything a user can make is bounded: sessions, command line length, output per
command, files, file size, history, REPL variables, substitution depth and nested `nix-shell`
environments (eight levels). The file limit counts what the user makes, not the machine's own
files (the home directory, the configuration, the README). `grep` uses fixed text so a
typed pattern cannot hang the server. `sudo` here only unlocks `nixos-rebuild`; it grants nothing.

### Settings

| Key | Default | Meaning |
|---|---|---|
| `terminal_max_sessions` | `8` | Sessions one owner may have open. |
| `terminal_session_ttl` | `1800.0` | Seconds a session may sit idle before it is forgotten. |
| `terminal_max_line_bytes` | `4096` | Longest command line (UTF-8 bytes). |
| `terminal_max_output_bytes` | `65536` | Output kept per stream for one command line; the rest is cut and the turn marked. |
| `terminal_history_size` | `200` | Command lines a session remembers. |
| `terminal_hostname` | `'nixos'` | Host name of a new machine. |
| `terminal_user` | `'demo'` | User name on the machine. |
| `terminal_max_files` | `200` | Files and directories the user may create (the machine's own are not counted). |
| `terminal_max_file_bytes` | `16384` | Largest simulated file. |
| `terminal_eval_enabled` | `True` | Let `nix eval`, `nix-instantiate` and `nix repl` use the runner. |

All are read live; a new hostname or user applies to sessions opened afterwards.

### Extending it

A command is a `CommandSpec(name, group, summary, usage, handler)` with an async handler
`(ctx, args) -> Outcome`. `TerminalApi(registry=...)` takes a registry: start from
`builtin_registry()` and `add(...)` yours (two with one name are refused). `TerminalApi(universe=...)`
replaces the simulated package set.

## 5. How it plugs into arche

* `CatalogApi` and `TerminalApi` have **no required dependency**. The catalog uses
  `NotebooksProtocol` to inject (without it everything but injecting works, and `inject` answers
  503); the terminal uses `RunnerProtocol` for evaluation (without it those three commands say
  they are unavailable). Optional providers start first, so the engine starts notebooks and the
  runner before them.
* The simulated runner learns the catalog's examples through
  `RunnerApi(scripts=curated_scripts())` in `build_engine()`: the one place that says what
  Nix Studio is made of. The runner itself knows nothing about the catalog.
* Notebooks gained `add_cells(owner, notebook_id, drafts, index=, expected_revision=)`: the
  batch version of `add_cell`, one transaction and one revision bump, returning an `Insertion`.
  `inject` is built on it; it is on `NotebooksProtocol` for anything else that needs it.
* `/health` now shows the catalog (entries, tags, whether it can inject) and the terminal
  (sessions, commands, packages, whether evaluation is available).

## 6. Things to know

* **The package versions and sizes are illustrative**, not a snapshot of nixpkgs. Packages that
  appear in the closure samples (`hello`, `python3`, `glibc`, `zlib`, ...) have real-shaped,
  consistent paths; the other fifteen get a closure of their own (themselves and the C library).
  Store hashes are made up, as in the samples.
* **Some output is a faithful imitation, not a copy**: the fetch report, `why-depends` file
  names, the `nixos-rebuild` activation lines and `systemctl status` follow the real format but
  are not produced by the real tools. Treat them as teaching aids.
* **The configuration reader is not an evaluator.** It finds three patterns anywhere in the
  text, so a line appended after the final `}` counts.
* **Evaluation in the simulated runner is a lookup**: in the REPL, `x = 2` followed by `x * 21`
  needs real Nix (or an answer the simulated runner knows). The catalog's examples all work
  without it.
* **A few simplifications, found while testing and left as they are:** `history` lists the lines
  typed *before* the one asking (a line is recorded when it finishes); `echo` understands `-n` but
  not `-e`; `which ls` reports `/run/current-system/sw/bin/ls`, a path that cannot itself be run
  (programs from the profile and from build results can be run by path); and enabling and then
  disabling the same service in one configuration counts as enabled, where real Nix would refuse
  the duplicate definition.
* **Sessions are per process and in memory.** Two servers do not share them, and a restart
  forgets them (a notebook is the durable thing).
* **Not in this step:** streaming terminal output, tab completion, a real pseudo-terminal, and
  a registry of derivations a user creates in notebooks (the catalog is curated; a user
  registry would be another `CatalogSource`).

## 7. What was verified

The whole project's suite: **1443 passed, 0 failed, 6 skipped** (the skips are the test files
that need packages the sandbox lacked: the real-FastAPI files and the redis and uvicorn ones).
That is 341 more tests than before this step. Everything framework-free is tested for real: the shell language (lexer, expansion, parser,
interpreter), the file system, every command family, the sessions, the catalog and its
injection through a real engine with the database, runner and notebooks modules. Closure paths
and sizes in the terminal are checked against the closure module's own analysis, and every
`expected` output of the catalog is checked against the simulated runner. The routes' own logic
is tested against stand-ins for FastAPI (`tests/test_nixstudio/test_catalog_terminal_routes_stub.py`).

Not run here: `tests/test_nixstudio/test_app_fastapi_catalog_terminal.py` is the first real check
of the new routes through FastAPI and runs once `uv sync` has installed fastapi and httpx. What
could be checked without FastAPI was: every route's answer was compared, key by key, with its
declared response model (nothing missing, nothing that FastAPI would silently drop). `ruff` and
`mypy` were not available, so typing is by hand and some lines in the new tests are longer than
100 columns: run your formatter once. The suite was run
under Python 3.12 with a minimal stand-in for pytest (the project targets 3.14); the three lines
in the existing code that use 3.14's unparenthesised `except A, B:` were adapted only in a
scratch copy, not in the delivered files.
