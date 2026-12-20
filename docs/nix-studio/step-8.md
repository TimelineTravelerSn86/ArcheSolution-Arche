# Step 8: real Nix, and search that is real

Two limits of the report, closed as far as can be done without Nix in the build environment,
with the rest made a one-command job for a machine that has it.

## 1. Validation against real Nix

```
tests/real_nix/test_real_nix.py          4 live tests (skipped without `nix`)
tests/real_nix/test_recorded_fixtures.py replays recorded Nix output; runs everywhere
scripts/capture_real_nix.py              records what a real Nix prints, as fixtures
.github/workflows/ci.yml                 new job `real-nix` (installs Nix, runs the live tests)
pyproject.toml                           marker `real_nix`
```

Each live test compares Nix Studio with **Nix's own answer**, got independently from the command
line, never with a number written into the test:

| Test | What it proves |
|---|---|
| runner | `let x = 2; in x * 21` evaluates to `42` through the real `nix-instantiate`, and the execution says `runner == "subprocess"`, not the simulation |
| closure | for the closure of the running `nix`, the analyser's path count and total size equal what `nix path-info --json -r --closure-size` reports; Nix's own `closureSize` of the root equals the sum |
| parser | the raw JSON of this Nix version parses to the same packages and bytes (no "closure is incomplete" warning) |
| diff | two real `.drv` files that differ in one variable are diffed through `nix derivation show`, and the result names the variable and both values |

**Do this on your machine (you have Nix 2.34.8):**

```sh
uv run pytest tests/real_nix -m real_nix -v          # the live evidence
uv run python scripts/capture_real_nix.py            # writes tests/fixtures/real_nix/nix-2.34.8/
git add tests/fixtures/real_nix && git commit        # now every CI run replays real output
```

*What I could and could not check:* the exact calls the live tests make were smoke-tested here
against the built-in samples (runner, closure and diff entry points all work). I had no Nix, so
the live tests themselves have **not** been run. If one fails, that is a finding, not a flaky
test: most likely Nix 2.34 prints `path-info` or `derivation show` JSON in a shape the parser
does not yet read. Send me the failure (or the recorded fixture) and the fix is a parser change
with a real regression fixture.

## 2. Search: SQLite FTS5

`SqliteNotebookStore.search` now uses an FTS5 index (one row per notebook title with its tags,
and one per cell), ranked by BM25.

* **Better:** results are ranked by relevance (titles before cells); case and accents are ignored
  (`creme` finds `Crème`); a word matches by its beginning (`clos` finds `closure`); every word must
  match; the excerpt lines up with the accented original.
* **Safe:** every word is quoted before it reaches FTS5, so no query a user can type is query
  syntax (`AND`, `"`, `NEAR(`, `*`, `col:x` are all just words). Tested with hostile input.
* **Kept:** a query containing a word with no letter or digit (`=`, `=>`, `x * 21`) cannot be
  tokenised, so it uses the previous substring scan, and the scan is also the fallback when a
  SQLite has no FTS5. Nothing that worked before stops working, with one deliberate exception:
  a *letters* query now matches word beginnings, not any substring inside a word (`lake` no longer
  finds `Flake`).
* **Derived data, not a migration:** the index is created by the store on first use and rebuilt
  from the notebooks if it does not match them (so existing databases are indexed automatically).
  `store.rebuild_search_index()` rebuilds it on demand; `store.search_engine` says `fts5`, `scan`
  or `unprepared`. It is maintained inside the same transaction as every write.
* **Honest numbers** (best of 5, one machine): at 16,000 cells the old scan takes 5.1 ms and
  FTS5 0.10 ms; at 1,000 cells 0.4 ms against 0.12 ms. SQLite's scan is already fast at personal
  scale, so the gain is *relevance and flat cost as data grows*, not raw speed.
* The old ordering (newest first) is pinned by a test for the scan fallback; the one test that
  pinned it for the indexed path now asserts the same hits with the title first.

## 3. How to do the rest

**Pooled database adapter (not built).** SQLite in WAL mode allows many readers beside one writer.
Implement `PooledSqliteDatabase` behind the existing `DatabaseProtocol`: one writer connection
behind the current lock, and `db_readers` read connections handed out from a queue by `read()`;
keep `:memory:` on a single connection (it is private to its connection). Settings: `db_readers`
(default 4). Tests: `assert_honours(DatabaseProtocol, pooled)`, a concurrent read-while-write test,
and `arche shake` on the composition. Do it when a real workload shows the single connection waiting.

**Identity (not built).** In order: (1) scoped tokens (a `scope` on each token and a check in the
routers), (2) per-client rate limiting using the pool's admission-control pattern (refuse early,
`429` with `Retry-After`), (3) e-mail links behind a small `MailProtocol` with an SMTP adapter
and a fake for tests. Each is one module that follows `arche new`.

## 4. Verified here

1,789 tests pass in the build sandbox (1,776 before, plus 13 for search); the only failures are
the same 7 that need `redis` and `httpx`. Your environment ran 1,908 with one failure, a wrong
assertion in a test of mine (`settings` count), fixed in this delivery.
