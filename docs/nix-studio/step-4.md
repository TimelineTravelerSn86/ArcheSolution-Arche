# Nix Studio, step 4: closures and diffs

The closure view and the diff view, as an API: read the dependency closure of any store path and
get back what a visualiser needs (sizes, layers, links, where the bytes are, why a package is
there, a Mermaid diagram), and compare two derivations or two closures to see why they differ.

Everything works with **no nix installed** (paste the command's output, or use a built-in
sample), and uses the real `nix` when it is there.

```
POST /api/closures                      read + analyse a closure            -> an id and the whole picture
GET  /api/closures/{id}/nodes/{node}    one package: sizes, dependencies, dependents, why
GET  /api/closures/{id}/mermaid         the closure as a Mermaid diagram
GET  /api/closures/{id}/weights         where the bytes are (treemap data)
POST /api/diff/derivations              why are two derivations different builds?
POST /api/diff/closures                 what changed between two closures?
GET  /api/closures/status, /api/diff/status
```

## What was added

```
nixstudio/nix/        NEW  the `nix` command line as an extension (+ store paths, version order)
nixstudio/closure/    NEW  parse `nix path-info --json`, analyse the graph, Mermaid, samples, cache
nixstudio/diff/       NEW  parse `nix derivation show`, diff derivations (recursively) and closures
nixstudio/api/        closure_routes.py, diff_routes.py; errors, schemas, support extended
```

Each follows the usual anatomy (protocols, properties, models, errors, `serialization.py`, service,
`api.py` connector). Here `serialization.py` is what reads Nix's JSON; the Mermaid exporter and the
text diff are separate files because they are not (de)serialisation.

## 1. Try it

```sh
B=localhost:8000/api

# a built-in sample (no nix needed)
curl -s $B/closures -H 'content-type: application/json' -d '{"path": "sample:python"}' > /tmp/c.json
jq '{id, path_count, total_size, roots}' /tmp/c.json
ID=$(jq -r .id /tmp/c.json)

curl -s $B/closures/$ID/nodes/glibc | jq '.why[].name'          # why is glibc here?
curl -s "$B/closures/$ID/mermaid?highlight=glibc&limit=12"        # paste into mermaid.live
curl -s "$B/closures/$ID/weights?top=5&by=pname" | jq

# YOUR real system (needs nix; a store path, or a symlink into the store)
curl -s $B/closures -H 'content-type: application/json' -d '{"path": "/run/current-system"}' | jq '{id, path_count, total_size}'

# paste what nix printed, from any machine
nix path-info --recursive --json $(which hello) > hello.json
jq -n --rawfile data hello.json '{data: $data}' | curl -s $B/closures -H 'content-type: application/json' -d @- | jq .path_count

# why do two builds differ?
curl -s $B/diff/derivations -H 'content-type: application/json' \
  -d '{"a": {"path": "sample:hello"}, "b": {"path": "sample:hello-patched"}}' | jq .summary
```

For real derivations: `nix derivation show --recursive $(nix-instantiate '<nixpkgs>' -A hello)` (or
`nix path-info --derivation`), saved to a file and sent as `data`, or give the `.drv` path as `path`.

## 2. Closures

`POST /closures` takes **one** of `data` (the text, or the parsed JSON, of
`nix path-info --recursive --json PATH`) or `path` (a store path, a symlink into the store such as
`/run/current-system`, `sample:<name>`, or an installable if enabled). `data` wins if both are
given. `root` narrows the analysis to what one package needs; `edges` is `reduced` (default),
`all` or `none`.

The answer:

| Field | |
|---|---|
| `id` | use it in the other routes; same content gives the same id |
| `roots`, `path_count`, `edge_count`, `total_size`, `complete`, `warnings` | `complete` is false if referenced paths are missing from the data (no `--recursive`) |
| `nodes[]` | per package: `id`, `path`, `hash`, `name`, `pname`, `version`, **`size`** (own NAR size), **`closure_size`** and `closure_count` (everything it needs, itself included, shared dependencies counted once), `references` (direct dependencies), `referrers` (direct dependents), `depth` (its layer), `in_cycle` |
| `edges[]` | `[dependent id, dependency id]` |
| `layers[][]` | ids per layer, in drawing order (reordered to cut crossing links) |
| `weights` | the heaviest packages as a share of the total, the rest lumped into `other` |

* **Layers**: a package's layer is the *longest* way down from a root, so every link points downwards.
* **Reduced edges** drop a link another chain already implies (`a -> c` when `a -> b -> c`); that is
  what makes a closure drawable. `all` gives the complete reference graph.
* **`GET /nodes/{node}`**: `node` is an id, hash, full name (`glibc-2.38-27`) or a plain name if only
  one package has it. `why` is a shortest chain of dependencies from a root, like `nix why-depends`.
* **`GET /mermaid`**: `direction` (`TD`, `LR`...), `limit` (the packages nearest the root first),
  `reduce`, `highlight` (always draws the chain to that package, even beyond the limit).
* **`GET /weights`**: `top`, and `by=pname` to add up all versions of a name.
* Analyses are kept in memory for `closure_cache_ttl` seconds (16 by default). After that the id
  answers 404 and you analyse again.
* Cycles should not exist in a store, but data comes from outside: they are handled (treated as one
  unit, flagged `in_cycle`, reported in `warnings`) and never loop.

## 3. Diffs

`POST /diff/derivations`: `{a, b, root_a?, root_b?, recursive: true, max_depth?}` where `a` and `b`
are `{data}` or `{path}` like above (`sample:hello` and `sample:hello-patched` exist). The answer:

```
summary: { compared, upgraded[{pname,from,to}], downgraded[], added[], removed[], rebuilt,
           flags[{derivation,key}], env_changed, sources_changed, stopped_early }
root:    { a, b, identical, system, builder, args, outputs_added, outputs_removed,
           env[],     <- changed variables
           sources[], <- added / removed / changed source files
           inputs[] } <- changed dependencies, each possibly with its own `diff` (a nested root)
```

* **Environment changes** (`env[]`): `kind` (added, removed, changed), `category` (**`flags`** for
  CFLAGS, LDFLAGS, configureFlags and the rest of `diff_flag_keys`; `version`; `source`; `other`),
  `a`/`b`, and `diff`: for a one-line value word-level `ops` (`equal`, `insert`, `delete`), for a
  multi-line value `hunks` with context lines. Real changes come first, flags before the rest.
* **`only_hashes`**: a store-path hash changes whenever anything beneath it does. A value that
  differs *only* in hashes is marked and sorted last: dim it in the interface.
* **Inputs**: matched by package name. `kind`: `upgraded`, `downgraded` (by Nix's own version order),
  `rebuilt` (same version, different build, because something below it changed), `added`, `removed`,
  `outputs` (a different set of outputs is used). Rebuilt and upgraded inputs carry a `diff`
  explaining *why*, down to the real cause, when their derivations are in the data
  (`--recursive`).
* **Each pair is explained once**, at the level nearest the root (the glibc upgrade appears under
  your package, not under the compiler wrapper that also changed because of it); elsewhere it is
  marked `shared: true` with no `diff`. Depth and total size are limited
  (`diff_max_depth`, `diff_max_nodes`); `stopped_early` tells you if a limit cut something off.

`POST /diff/closures`: `{a, b}`. Packages added, removed, `changed` (versions differ) or `rebuilt`
(same version, new build), with `size_a`, `size_b`, `delta`, biggest change first, plus totals and
`unchanged`. This is `nix store diff-closures` as data.

## 4. What may be asked of nix

Reading a closure or derivation by `path` runs `nix path-info` / `nix derivation show`. The rules
are in one place (the `nix` extension) and apply to both:

* No shell is ever used; arguments are passed whole. Anything that starts with `-` is refused.
* A **store path** (or a file inside one) is always fine. An **absolute symlink** such as
  `/run/current-system` is followed and must land in the store (`nix_resolve_symlinks`). Relative
  paths are not accepted.
* **Installables** (`nixpkgs#hello`) are refused unless `nix_allow_installables = true`: evaluating
  them can run code and fetch from the network.
* nix runs with no secrets in its environment, in an empty private directory, and is killed (with
  everything it started) on a timeout or if it prints more than `nix_max_output_bytes`.
* The answer to "who may ask" is the same as for everything else: today, anyone who can reach the
  API (there is one built-in user). Reading what is installed on the host is a read-only query, but
  add authentication before exposing this beyond your machine.

Without nix, those paths answer 503 with instructions to paste the output instead.

## 5. Settings

**Nix command line**

| Key | Default | Meaning |
|---|---|---|
| `nix_command` | `'nix'` | The nix executable (a name on PATH or a path). |
| `nix_args` | `'--extra-experimental-features nix-com...'` | Arguments put before every nix call (shell-style quoting). The default makes `nix path-info` and `nix derivation show` work where nix-command is not yet enabled. |
| `nix_timeout` | `30.0` | Seconds a nix call may take before it is killed. |
| `nix_max_output_bytes` | `33554432` | Most a nix call may print (UTF-8 bytes); beyond that it is killed. |
| `nix_resolve_symlinks` | `True` | Accept an absolute path such as /run/current-system that points into the store. |
| `nix_allow_installables` | `False` | Accept flake references and attribute paths (`nixpkgs#hello`). Off by default: nix may evaluate code and fetch from the network to answer. |

**Closures**

| Key | Default | Meaning |
|---|---|---|
| `closure_max_paths` | `20000` | Most store paths one closure may have. |
| `closure_max_input_bytes` | `33554432` | Largest pasted `nix path-info --json` text accepted (UTF-8 bytes). |
| `closure_samples` | `True` | Allow the built-in `sample:<name>` closures. |
| `closure_cache_size` | `16` | Analyses kept for reuse (0 keeps none). |
| `closure_cache_ttl` | `3600.0` | Seconds an analysis stays reusable. |
| `closure_layout_sweeps` | `4` | Passes that reorder each layer to cut crossing edges (0 orders by weight only). |
| `closure_mermaid_limit` | `150` | Most packages a Mermaid export may show. |
| `closure_weights_top` | `20` | Heaviest items a weight breakdown lists. |

**Diffs**

| Key | Default | Meaning |
|---|---|---|
| `diff_max_input_bytes` | `33554432` | Largest pasted `nix derivation show` text accepted (UTF-8 bytes). |
| `diff_max_derivations` | `10000` | Most derivations one document may hold. |
| `diff_max_depth` | `6` | How many levels of rebuilt inputs a recursive diff follows. |
| `diff_max_nodes` | `300` | Most derivation pairs one diff compares before it stops following inputs. |
| `diff_context_lines` | `3` | Unchanged lines shown around a changed line. |
| `diff_max_value_chars` | `20000` | Longest environment value compared (longer ones are cut, and say so). |
| `diff_flag_keys` | `'CFLAGS,CXXFLAGS,CPPFLAGS,LDFLAGS,NIX_...'` | Comma-separated environment variables treated as build flags: a change to one is reported on its own. |
| `diff_samples` | `True` | Allow the built-in `sample:<name>` derivations. |

## 6. What nix output is understood

`nix path-info --json` in its list form (older Nix), as an object keyed by store path (Nix 2.19+, with
`null` for invalid paths), and without the store directory (`--json-format 2`), also wrapped as
`{"storeDir", "info"}`. `nix derivation show` with `inputDrvs` as lists of outputs or as
`{outputs, dynamicOutputs}`, wrapped in `{"derivations": ...}`, or the newer `inputs: {drvs, srcs}`
layout. Fields not listed are ignored, so a field Nix adds later does not break anything.

**These readers were written from Nix's documented formats and tested against hand-written examples
of each; I could not run a real nix here.** If your nix prints something they cannot read, send me
the text (or the first few entries) and I will add the shape.

## 7. Things to know

* **Samples are made up** (real package names and plausible sizes, fabricated hashes) in the exact
  shape nix prints. Turn them off with `closure_samples` / `diff_samples` in production.
* **The cache is in memory**, so analyses do not survive a restart and each server has its own. A
  store path's closure never changes, so a persistent cache (Redis or the database) would be safe to
  add later behind `AnalysisCache`; I left it out because nothing needs it yet.
* **Size is the uncompressed NAR size** (what `nix path-info -s` says), not what you download.
* **A closure of a whole NixOS system** is thousands of packages: analysis takes about a second
  (checked at 3000 packages) and the response is a few MB; use `edges: none` or `root` if you do
  not need every link.
* Version comparison follows `builtins.compareVersions` exactly, including its rule that only `pre`
  is a pre-release (`1.0rc1` is *newer* than `1.0` to Nix).
