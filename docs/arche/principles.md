# Arche: the first principles, and how each is held to account

*The first principle is that of which all things consist, from which they first come to be,
and into which they are finally resolved.* (Aristotle, Metaphysics I.3, paraphrased)

The word **ἀρχή** means both *beginning* and *rule*. The design takes both senses seriously:
a small number of principles **begin** the system (everything is derived from them) and
**govern** it (nothing is allowed that contradicts them). A principle that is only written
down governs nothing, so each one below has four things: a statement, the mechanism that
realises it, a formal property, and **a check that fails when the code breaks it**.

```
principle ── mechanism ── formal property ── executable check ── test
   P1          contracts     (Prop. 7.4)        arche.audit P1      test_core_contracts.py
   ...
```

## 1. From the senses of *arche* to mechanisms

| Aristotle's sense | In the design | Realised by | Held to account by |
|---|---|---|---|
| *that from which* things come to be | the kernel and the Engine; everything else starts from them | `arche.core` (no policy), `Engine.start` | `arche lint`: nothing but the composition root imports the Engine (P4) |
| *that of which* things consist | a module **is** its contract: protocols and plain data | `typing.Protocol`, frozen dataclasses | `conformance()`: a service is checked to *have the shape* of its protocol (P1) |
| *that into which* things resolve | shutdown: every extension releases its resources, in reverse | `Engine.stop`, reverse waves | `test_when_one_member_of_a_wave_fails...`: nothing is left half-open |
| the keel of the ship | the composition root | `Engine`, `nixstudio.app.build_engine` | P4 audit |
| water takes the shape of its vessel | structural typing | `Protocol`, `SettingsSwitch` | `conformance()` accepts any object of the right shape, whatever its ancestry |
| water finds its own level | the order is computed, not remembered | `resolve()` → **waves**: the level of an extension *is* its wave number | `test_the_number_of_waves_is_the_longest_chain_of_dependencies` |
| water is transparent | the running system can be read | `Plan.to_dict/to_mermaid/to_dot`, `Engine.startup_profile`, `HealthReport.impact`, `arche plan` | P6 audit |
| the *apeiron*, the boundless | open extension without modifying the centre | `Connector`, `arche new` (a module costs one command and passes the audit as written) | `test_a_scaffolded_module_follows_the_anatomy...` |

## 2. The seven principles

| | Principle | Mechanism | Check (`arche.audit`) | Where it is tested |
|---|---|---|---|---|
| **P1** | Depend on contracts, not on implementations | `typing.Protocol` contracts; `contract_of` (names) and `strict_contract_of` (shapes) fingerprints; `conformance()` | *live*: every registered service honours its protocol; keys are Protocols. *static*: no extension imports another extension's implementation (`service`, `api`, `adapters`, ...), only `protocols`, `models`, `errors`, `properties` | `test_core_contracts.py`, `test_the_real_nix_studio_composition_honours_all_seven_principles` |
| **P2** | Every module has the same anatomy | `api.py`, `protocols.py`, `properties.py`, `__init__.py` always; `models`, `errors`, `service`, `adapters/` when needed; **`arche new`** writes them | *static*: required files; `__init__` re-exports only; third-party imports only in `adapters/` | `test_static_audit_*`, `test_the_real_source_tree_has_the_standard_anatomy_everywhere` |
| **P3** | Reserve, do not require | `SettingRef` descriptors beside the code that uses them; settings *collect* them | *live*: no key reserved twice; every default survives its own cast; every setting has a description (it is what `explain()` prints) | `test_reserved_settings_are_checked_for_collisions...` |
| **P4** | Compose in one place | only `arche.engine` and the application's `build_engine` know the Engine | *static*: an extension importing `arche.engine` is an **error** | `test_static_audit_forbids_knowing_the_engine...` |
| **P5** | Degrade, do not collapse | optional dependencies; late edges; `attenuate()` caps optional trouble at `degraded` | *live*: reports how much of the wiring is optional | `test_attenuation_never_raises_a_status...` |
| **P6** | Be inspectable | plan, health (now with **impact**), contract fingerprints, startup profile | *live*: an extension that acquires resources but never reports health is flagged | `test_an_extension_that_acquires_resources...` |
| **P7** | Fail early and say why | `wire()` raises at assembly; every required cycle is reported; contracts can be **enforced** | *live*: a wiring error is the finding, with the names involved | `test_a_wiring_mistake_is_the_finding_for_principle_7`, cycle tests |

Run all of it: `arche check nixstudio.app:build_engine` (live, plus the source of the packages
it uses) and `arche lint src/arche src/nixstudio --strict` (static; imports nothing).
Severity follows consequence: *error* = a promise is broken, *warning* = a smell, *info* = a
measurement. `--strict` makes warnings fail too.

## 3. What is new in Step 7, with its proofs

Notation as in the report: `E` extensions, `A` arcs (provider → consumer), `π` the start order,
`late` arcs are those whose provider starts after the consumer.

### Proposition 7.1 — the resolver is linear and makes the same choices

The original resolver (Listing 3.2) scanned the remaining set at every step: `O(n(n+m))`. The
new one keeps, for each extension, the number of required providers still unplaced
(`hard_left`) and of optional ones (`soft_left`), and two priority queues keyed by
registration index: `ready` (`hard_left = 0`) and `complete` (`hard_left = soft_left = 0`).

*Claim.* It places exactly the extension the original would: the least registration index in
`complete`, or, if that is empty, in `ready`. *Proof.* By induction on the step: the counters
equal the numbers of unplaced providers, so `ready` and `complete` hold exactly the original's
`ready` and `complete` sets (stale entries are skipped when popped); both choose the minimum
index. Each extension is pushed at most twice and each arc decrements one counter once, so
the cost is `O((n+m) log n)`. ∎ *Checked:* `test_the_linear_resolver_makes_exactly_the_choices_of_the_original_algorithm`
(300 random graphs, cyclic and acyclic; the original is kept in the test as the oracle) and
4,000 more in the development run.

| n (extensions) | original (ms) | new (ms) | speed-up |
|---:|---:|---:|---:|
| 500 | 8.2 | 0.8 | 9.9× |
| 1,000 | 34.8 | 1.7 | 20.3× |
| 2,000 | 168.2 | 3.9 | 42.9× |
| 4,000 | 786.1 | 8.2 | 95.9× |

*(One machine, best of 2–3 runs, random DAGs with two required and one optional arc per
extension. The ratios are the point; the absolute values are not claims. Output was verified
identical at every size.)* At the 12 extensions of Nix Studio none of this matters; it removes
the last place where the platform could not host hundreds of extensions.

### Proposition 7.2 — every loop is reported (Theorem 3.1, completed)

Theorem 3.1 says a start order exists if the required arcs are acyclic. When they are not,
the algorithm stalls with a non-empty remaining set `R`. The cyclic part of `R` is its
non-trivial **strongly connected components** (SCCs) of the required-dependency graph, found
with an iterative Tarjan pass. `DependencyCycleError.cycles` holds one closed walk per such
component, `.cycle` the first. *Proof sketch.* A vertex lies on a cycle iff its SCC has more
than one member (an extension never requires itself), so reporting a walk inside every
non-trivial SCC leaves no cycle unreported, and a walk is never reported for a vertex that
only *waits* for a cycle. *Checked:* `test_one_loop_is_reported_for_every_cyclic_component...`
compares the reported components with an independent Floyd–Warshall computation.

### Proposition 7.3 — waves: the level water finds

Define `wave(e) = 1 + max wave(p)` over the arcs that are not late **and not deferred** (and 0
if none; *deferred* arcs are explained in Proposition 7.6). Late arcs
are the only ones that point backwards in `π`, so the rest form a DAG and the recursion is
well-founded. Then: (i) the waves partition `E`; (ii) every non-late arc goes to a strictly
later wave; (iii) the number of waves equals the length of the longest chain of
dependencies, so **no start-up can use fewer sequential steps**, and this one uses exactly
that many; (iv) the extensions of one wave do not need each other, so they may start
together. `Engine(startup="concurrent")` starts wave by wave and stops them in reverse.
Rollback is preserved: every member of a wave is allowed to finish before the outcome is
judged, so those that did start can be stopped in order, and *all* failures of the wave are
reported together. `Engine.startup_profile()` returns the measured `total`, the `serial` sum,
and the **critical path**, a lower bound for any start-up. *Real wiring, measured:* the 11
Nix Studio extensions that need no third-party package fall in **5 waves**
(`arche.logging` | `pool`, `nix` | `database`, `runner`, `closure` | `notebooks`, `diff`,
`terminal` | `catalog`, `auth`).

### Proposition 7.4 — health propagates along dependencies, and never lies about the total

A database that is down makes the notebooks service useless although it reports `ok`.
Define the effective status

    eff(e) = h(e)  ⊔  ⨆ over providers p of e :  attenuate(eff(p))

where a required provider passes its status on unchanged and an optional one can make `e`
at worst `degraded` (P5). The statuses `ok < degraded < down` form a finite lattice and the
equations are monotone, so a least solution exists and Kleene iteration reaches it in at
most `2n+1` rounds (each round that changes anything raises some status, and each status can
rise twice). Two consequences, both tested on random graphs: `eff(e) ≥ h(e)` for all `e`, and
**the worst effective status equals the worst reported status**, because attenuation never
creates a status nobody reported. So propagation *explains where trouble spreads*; it cannot
invent or hide trouble, and `HealthReport.status` is unchanged. `HealthReport.impact` and
the `"impact"` key of `/health` appear only when something is actually blocked, so a healthy
report is byte-for-byte what it was.

### Proposition 7.5 — conformance is a sound *shape* check

`conformance(P, s)` returns `()` only if, for every public member of `P`: the member exists
on `s` (found without running properties), and a method is callable and every call form the
protocol permits (required arguments only, or all of them, by position or by name, with
`*args`/`**kwargs` probed) binds to the implementation's signature. It is **not** a proof of
behaviour and does not compare annotations (that is mypy's job). It exists to turn "an
`AttributeError` inside a request" into "extension X does not honour Y: missing `query`" at
start-up. `strict_contract_of(P)` fingerprints the whole surface (module, member kinds,
parameters) and so changes when a parameter is added, a method becomes async, or a method
becomes a property, none of which the name-only `contract_of` can see.
`contract_of` is **unchanged**, so every fingerprint quoted in the report still holds
(`test_the_original_fingerprints_in_the_report_are_unchanged`).

*Rollout.* `Engine(contracts="warn")` is the default: a violation is logged and listed in
`engine.violations`. Use `"enforce"` in tests and in CI once `arche check` is green. Against
the real code, all 11 services of the Nix Studio composition (everything except the settings
extension, which needs pydantic) honour their protocols.

## 4. What the audit found in the existing code

Run on the source as received, the static audit confirmed the anatomy claim of Table 3.3
(all 13 extension packages have the required files) and found nine real violations of
P1/P2 (plus two that were my own rule being too strict, which is why `properties` counts as
contract vocabulary), now fixed without changing behaviour (the whole test-suite is unchanged):

* four Nix Studio modules imported `arche.logging.naming` for Nix's base-32 and hash folding.
  Those two pure functions are Nix's hash format, not logging: they moved to
  `arche.core.nixhash`; `arche.logging.naming` re-exports them, so old imports still work.
* the catalog imported the runner's `simulated` module for the `Scripts` type; the runner's
  public surface now exports `Scripts` and `normalise`.
* the catalog's `__init__` defined `curated_scripts`; it now lives in `catalog/scripts.py`.
* the live audit found one gap in P6: `arche.logging` acquired resources but never reported
  health. `LogApi.health()` now reports `degraded` once a queued sink has dropped records.

A property-based test that audits the real composition (`test_the_real_nix_studio_composition_honours_all_seven_principles`)
keeps all of this from regressing.

## 5. The four limits of Step 7, and what became of each

Step 7 ended with four stated limits. Step 7.1 closes each as far as it can honestly be
closed, and says what is left.

| Limit (as first stated) | Closed by | What honestly remains |
|---|---|---|
| Contracts are checked by shape, not behaviour or annotations | `conformance(..., annotations=True)`; **laws** (`@law(Protocol)`, `check_laws`, `assert_honours`, `arche check --laws`) | Behaviour is only as strong as the laws written; the type comparison is conservative (see 7.7) |
| The static audit cannot see a dynamic `importlib` call | literal `import_module("x")` / `__import__("x")` are audited like any import; a *computed* name is reported as unauditable; a run-time **namespace audit** finds the Engine inside a loaded extension | an import executed inside a function after the audit, with a computed name, can still hide |
| A secret dependency is safe only by luck of registration order, and nothing sees it | `audit_engine` finds protocols **imported but not declared**; `arche shake` / `arche.testing.shake` starts the system many times with shuffled registration order and jittered hooks | a dependency through a global, a file or a socket is invisible; a clean shake is evidence, not proof |
| Waves are conservative: optional arcs always order start-up | `ModuleSpec.deferred`: optional dependencies used only after start-up; relaxed start waves and a full layering for stopping | the declaration is a promise by the author; the engine cannot verify it, only `shake` and review can |

### Proposition 7.6 — use-time dependencies relax start-up and never stop-up

A consumer often receives a provider only to *use it later* (a runner calls the pool when a
cell runs, never while the runner starts). Declaring it in `ModuleSpec.deferred` (a subset
of `optional`, enforced) marks the connection `Edge.deferred`. Then:

* the **start waves** ignore deferred arcs: `wave(e) = 1 + max wave(p)` over arcs that are
  neither late nor deferred. They never have more layers than before.
* the **full layering** `full_waves` still counts them, and `Engine(startup="concurrent")`
  stops in the **reverse of the full layering**. Every non-late arc points forward in it, so
  a consumer's group stops completely before the group of any provider it was connected to
  begins. A consumer's `stop()` may therefore still use a provider it declared as use-time
  only. Sequential order, and so every existing guarantee, is untouched.
* the connection is still *made* while wiring, so the consumer holds the service from the
  start; only the *ordering* of start hooks is relaxed.

Soundness rests on one promise the author makes: *the consumer's `start()` does not use the
deferred provider.* That is exactly the situation `shake` provokes. *Real wiring:* of 24
connections, 11 are declared use-time (runner→pool, notebooks→runner, closure→nix and pool,
diff→nix, pool and closure, catalog→notebooks, terminal→runner, auth→notebooks and terminal),
after reading the seven start hooks: the runner's only logs, auth's only purges its own
tables, and the other five have none. The start waves drop from **5 to 4**. On this
composition start-up *time* does not change (about 1.4 ms either way: every hook is fast);
the gain appears once a start hook blocks on the network, as a Redis or HTTP client does.
*Checked:* `test_waves_and_full_waves_obey_their_laws_on_random_graphs`,
`test_use_time_dependencies_start_together_and_still_stop_consumer_first`, and 40 shaken
starts of the real composition (all ended in the same state).

### Proposition 7.7 — what `annotations=True` does and does not claim

For each protocol method, a parameter must accept at least what the protocol promises
(contravariance) and the result must be at most what the protocol promises (covariance), with
the numeric tower of PEP 484 (`int` is accepted for `float`). It is built to **under-report**:
a name only imported for type checking, a `TypeVar`, a `Literal`, generic arguments
(`list[int]` against `list[str]`), a protocol that cannot be used with `issubclass`, and the
**result of any decorated function** (`@contextmanager` keeps the generator's annotation while
returning a context manager) are all treated as compatible. Findings are *warnings* in the
audit (a smell); a failed *law* or a missing member is an *error*. Run on the real
composition it found no real mismatch, and two false alarms that the rules above now prevent
(both are regression tests).

### What running the new checks on the real code found

* `nixstudio.nix` imported `PoolProtocol` without declaring it. It is only an annotation in
  `offload.py`, so the import is now type-only (`TYPE_CHECKING`), which is the accurate fix:
  there is no dependency to declare.
* All 11 real services honour their protocols by shape, by annotation and by their laws.

## 6. Still true, stated plainly

* Contracts are not proofs of behaviour. Write laws for the promises that matter.
* The audit reads imports. It cannot read intent: a dependency that travels through a global,
  a file, an environment variable or a socket is invisible to it.
* `shake` starts real extensions: use it with in-memory or throw-away resources.
* Concurrent start-up is opt-in, and a declaration of `deferred` is a promise. Declare only
  what you have read.

## Form: knowing what the system is

Aristotle lists among the meanings of *arche* that from which a thing is first known, and that
whose decision moves what is moved (*Metaphysics* Δ.1). `arche.form` gives both to a running
composition: `arche.lock` is where you learn what the system is, and a change to it happens only
when someone decides to commit it.

The **form** is the declarations: extensions, contracts, connections, reserved settings. It is
named by a **generation**, hashed and written like a Nix store path.

| Proposition | Statement | Tested in |
|---|---|---|
| 9.1 | The generation does not depend on the order of registration, or on code behind a contract | `test_form_diff.py` |
| 9.2 | Whether a changed signature rejects a call that used to work is decided exactly by trying the compulsory keywords plus at most one more | `test_form_compat.py`, every pair of small signatures |
| 9.3 | The diff is empty exactly when the generations are equal | `test_form_diff.py` |

*Proof of 9.2.* Binding depends only on the number of positional arguments and the set of keyword
names. A rejection is caused by too many positionals, an unknown name, a name already filled by
position, or a compulsory parameter left empty. Removing the optional keywords that are not the
cause leaves a call that the old signature still accepts and the new one still rejects.

## Lifecycle guarantees

* `start` and `stop` never interleave.
* A start that fails or is cancelled stops what it had started.
* A stop that has begun runs to its end, even if its caller is cancelled.
* A hook cannot start or stop its own engine.

Tested in `tests/test_engine/test_engine_lifecycle_guarantees.py`.

## Limits: the rule that says no

Aristotle's fifth sense of *arche* is the one whose decision moves what is moved: the rule.
`arche.limits` is where a system decides how much may be asked of it, by whom, and how fast. It
is Principle 5 made active: shed load on purpose before it sheds you.

| Proposition | Statement | Tested in |
|---|---|---|
| 10.1 | In any window of length t, the cost admitted is at most capacity + rate x t | `test_limits_service.py` |
| 10.2 | A refusal takes nothing, and waiting for its `retry_after` is enough | `test_limits_service.py` |
| 10.3 | The table never exceeds `max_keys`; forgetting a full bucket loses nothing | `test_limits_service.py` |
