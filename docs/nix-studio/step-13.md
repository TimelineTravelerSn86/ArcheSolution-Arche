# Step 13: the same notebook, the same result

## Why

Each Nix cell was evaluated alone, so a name defined in one did not exist in the next, and
`<nixpkgs>` was whatever the machine happened to have. A notebook could not build on itself,
and two people opening it could get different answers.

## What was built

A module, `nixstudio.scope`, that turns a cell into the program Nix is asked to evaluate. It is
a pure function of the notebook's source: there is no evaluation state to get out of step.

### Definitions

A cell that starts with a binding (`name = ...;` or `inherit`) is a set of definitions. No Nix
expression can start that way, so nothing has to be marked. Running it lists the names.

```nix
pkgs = import <nixpkgs> { };
```

```nix
pkgs.hello.version
```

A cell sees the definitions of the cells **above** it, as nested `let` blocks: the nearest one
wins, and nothing below can change what a cell means. Which cells were run, and in what order,
makes no difference. Nix's messages are turned back into cell and line (`«cell 3»:1:12`), with
cells numbered as the notebook shows them.

### The lock

```nix
# nixpkgs: <40-character commit>
pkgs = import <nixpkgs> { };
```

Among the comments that open any Nix cell, this pins `<nixpkgs>` for the whole notebook, and it
travels with every export. Only a commit is accepted: a branch moves. This prints one:

```sh
git ls-remote https://github.com/NixOS/nixpkgs nixos-26.11
```

The pin is passed as `-I nixpkgs=<url>`, and shows in the command recorded with the run.

### Fetching

The first run of a pinned cell on a machine downloads nixpkgs. Before the cell, the runner
evaluates `<nixpkgs>` alone under `runner_fetch_timeout` (300 s), so the cell keeps its usual
time budget and no user code runs under the longer one. A sandbox stays up between the two
(`HoldingRunner`). The subprocess runner gives every cell a throw-away `HOME`, so for pinned
cells Nix's cache is kept in `runner_nix_cache`; without that each run downloaded it again.

## Settings

| Key | Default | Meaning |
|---|---|---|
| `scope_enabled` | `true` | definitions across cells and lock lines |
| `scope_nixpkgs_url` | GitHub archive, `{rev}` | where a commit is fetched from |
| `runner_fetch_timeout` | `300` | seconds for the download |
| `runner_nix_cache` | `state/nix-cache` | Nix's cache for pinned cells (subprocess runner) |

## Limits

* The lock covers Nix cells. Bash cells and terminals use the sandbox's own nixpkgs.
* Changing a definition does not mark the saved output of the cells below it as out of date.
* Every new commit adds a copy of nixpkgs to the store, and nothing collects it. Watch the disk
  of a server that strangers can use, or point demo users elsewhere.
* A download holds one of the runner's slots until it ends.
