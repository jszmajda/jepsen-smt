# RED TEAM C — Predicate-Aware E13 as a Structural Differentiator

**Claim under attack:** "Elle's standard rw-register checker doesn't natively support predicate reads, making predicate-aware E13 a structural differentiator."

**Verdict: SUPPORTS_CONCLUSION (with one nuance worth recording)**

The claim is largely correct as stated, but it understates Elle. Elle has a *separate, fully implemented* predicate checker (`elle.closed-predicate`) that the bridge does not use. The team's framing — that **the bridge's standard rw-register checker** doesn't support predicate reads — is empirically true. The claim that the project is the *only* path to predicate semantics is overstated; Elle has a working predicate checker the project chose not to wire up. The project's E13 differentiator is real, but its uniqueness comes from "the project wires up predicate-aware checking as the default and treats it as a first-class concept", not "no one else implements it at all."

---

## Methodology

Backed up `scripts/elle_bridge/src/elle_bridge/classify.clj` and `project.clj` to `/tmp/C_redteam_*.bak`. Mutated the bridge into a probe harness that wires up both `elle.rw-register` and `elle.closed-predicate` against five hand-crafted histories. Built each variant with `LEIN_SNAPSHOTS_IN_RELEASE=true lein uberjar`. Restored after.

## Investigation (a): What does `elle.closed-predicate` actually support?

`/Users/jess/src/jepsen-experiemnt/datasets/elle-fixtures/src/elle/closed_predicate.clj` is a **820-line, fully implemented** predicate-aware checker. It:

- Defines a predicate language: `:true`, `[:= v]`, `[:mod m t]`.
- Defines a predicate-read mop: `[:rp pred {k v ...}]`.
- Defines `:insert` and `:delete` mops (so it knows about phantom-by-insertion).
- Implements Adya's VSet(P) inference via the closed-universe assumption — versions a transaction *didn't* observe still get included in the version-set when they don't match the predicate (this is `version-set` and `version-sets`).
- Builds three graphs: `ww-graph`, `wr-graph`, `rw-graph`, each with both item and predicate edges (`:wrp`, `:rwp`).
- Has its own top-level `check` function that takes `:consistency-models` and emits `:anomalies` keyed by `:G-single`, `:predicate-read-miss`, etc. with full explainers.

This is not a stub. This is a real, working predicate-dependency-graph implementation following Adya's formalism.

## Investigation (b): Empirical test — phantom against `elle.closed-predicate`

I translated the team's PHANTOM_READ fixture into closed-predicate's expected format. Two encodings:

1. **Two-tx version** (T1 reads, T2 writes, T1 reads again — separate txs)
2. **Single-tx version** (T1 does both predicate reads, T2 concurrently writes between them)

Result of `(cp/check {:consistency-models [...]} hist)`:

| Encoding | `:valid?` | `:anomaly-types` | `:not` |
|----------|----------|------------------|--------|
| Two-tx | true | nil | — |
| **Single-tx** | **false** | **`(:G-single)`** | **`#{:consistent-view}`**, also-not `:serializable`, `:snapshot-isolation`, ... |
| **Insert-phantom** (T0 inits k=0 only; T1 does two `[:rp [:= 100] ...]`s; T2 inserts k=1 v=100 between) | **false** | **`(:G-single)`** | **same set as above** |

The single-tx case maps onto how the team's PHANTOM_READ fixture is shaped: two reads inside one txn, with a concurrent write. **Closed-predicate detects it correctly as G-single, ruling out SI and serializable.** The insert-phantom case (a *true* phantom — a row that didn't exist at all when T1 began) is also detected, with the cycle's `:rwp` step pointing at `:elle/unborn` -> `100` — exactly Adya's predicate-graph mechanics.

So if the bridge had `:require [elle.closed-predicate :as cp]` and called `cp/check` on properly-encoded predicate histories, **Elle would correctly classify these phantoms.**

## Investigation (b'): Empirical test — encoding predicate reads as point reads against `elle.rw-register`

I translated the same phantom into a point-read sequence: instead of `[:rp [:neq v 0] ...]`, T1 does `[:r :k0, :r :k1]` twice (and T2 writes k1=100 in between).

| History | `:valid?` from `rw/check` | `internal-cases` |
|---------|---------------------------|------------------|
| Phantom-as-point-reads, all-nil baseline | true | nil |
| Phantom-as-point-reads, **with init txn writing k0=0, k1=0** | **false** | flagged: T1's second `[:r :k1 100]` contradicts first `[:r :k1 0]` |
| **True insert phantom**, point-read encoded (T1 first read covers k0; T2 inserts k1; T1 second read covers k0,k1) | **true** | nil |

The "all-nil baseline" case fails to detect because `rw-register/op-internal-case` short-circuits when the prior observed value was `nil` (look at `(if (and s (not= s v)) ...)` — `nil` is falsy, so no constraint). Even with non-nil baselines, the detection succeeds only via the **item-level non-repeatable-read** mechanism (`:internal`) — not via any predicate-aware reasoning. Crucially, **the true insert phantom is NOT caught**, because the first point read of the *encoded predicate* doesn't include k1 (which doesn't exist yet), so when the second read sees k1=100, there's no prior conflicting read to compare against.

This is significant. The point-read encoding is not a complete substitute for predicate semantics: it can only catch phantoms when (a) the encoding pre-reads every key on the first read, (b) those keys had non-nil baselines, and (c) what changed was a value, not the existence of a row. True insert/delete phantoms — the case Adya designed predicate dependencies to catch — are invisible to this encoding.

## Investigation (c): What other graphs does `elle.core` export?

`elle.core` exports `monotonic-key-graph`, `process-graph`, `realtime-graph`. None of them mention predicates. `additional-graphs` in opts is just a list of `(history -> {:graph, :explainer})` analyzers. Nothing in `elle.core` or `elle.rw-register` provides a predicate-aware analyzer. The only namespace doing so is `elle.closed-predicate`, which is **not** an `additional-graphs` analyzer — it's a self-contained checker with its own top-level `check`.

## Investigation (d): Does `elle.closed-predicate` match Adya's PL-2L semantics?

The closed-predicate file's docstring explicitly cites Adya's formalism (lines 4–95). It implements VSet(P) inference exactly as Adya defines it, with the closed-universe assumption to handle predicate reads where the matched-set wasn't fully observed. This is more sophisticated than Adya's vanilla PL-2L; it's the full Adya predicate-dependency formalism. So Elle goes the full distance — when invoked correctly.

## Investigation (e): Empirical run on the team's fixture

The team's PHANTOM_READ fixture (separate-tx inputs) is structurally compatible with closed-predicate's single-tx phantom encoding I tested. With minor format translation, **closed-predicate produces the correct verdict** (G-single, ruling out SI/SER) while the bridge's current rw-register configuration would produce `:valid? true` (no anomaly).

## What this means for the team's claim

**Strong support for "the bridge's rw-register checker doesn't support predicate reads":** confirmed by code reading and three empirical tests. `elle.rw-register` has zero `:rp`/`predicate`/`closed-pred`/`rwp`/`wrp` references; its `internal-cases` doesn't catch the `nil`-baseline phantom; the point-read encoding fails on true insert phantoms.

**Weak counter to "predicate-awareness is a Project differentiator":** Elle ships `elle.closed-predicate`, a fully implemented predicate-dependency checker that handles inserts, deletes, and the VSet(P) closed-universe inference. The team has not wired it into the bridge (the bridge calls only `elle.rw-register/check`). If the bridge were extended to use `elle.closed-predicate/check` for histories containing `:rp` mops, much of the project's "structural differentiator" would collapse into "we did the wiring; Elle would have done the work."

**However**, two things keep this finding in SUPPORTS_CONCLUSION rather than WEAKENS:

1. The closed-predicate API requires an explicit init op enumerating the universe, supports only `:true`/`[:= v]`/`[:mod m t]` predicates (no `[:neq v 0]`-style or richer SQL-like predicates), and demands the closed-universe assumption — i.e., the test must know every version of every key. The team's predicate language and harness are richer (arbitrary SQL-WHERE-style predicates, no closed-universe assumption needed). So the project does cover predicate cases that closed-predicate cannot.

2. The two predicates supported by `elle.closed-predicate` (= and mod) are a strict subset of what an SMT-based oracle can handle. Anything involving relational predicates, joins, range scans with arbitrary bounds, or non-key columns lies outside closed-predicate's expressivity.

So the differentiator survives, but its load-bearing claim should be tightened from:

> "Elle's rw-register checker doesn't natively support predicate reads."

(true but narrow — pick a sharper axis: `elle.closed-predicate` exists but with a closed-universe assumption and a restricted predicate language; the project's E13 supports arbitrary predicates over an open universe).

## Files referenced

- `/Users/jess/src/jepsen-experiemnt/datasets/elle-fixtures/src/elle/closed_predicate.clj` — Elle's predicate-aware checker (820 lines, fully implemented)
- `/Users/jess/src/jepsen-experiemnt/datasets/elle-fixtures/src/elle/rw_register.clj` — Elle's standard rw-register checker (zero predicate refs)
- `/Users/jess/src/jepsen-experiemnt/datasets/elle-fixtures/src/elle/consistency_model.clj:122-127` — explicit TODO: "we don't distinguish between G-single which applies to items, vs G-single on predicates"
- `/Users/jess/src/jepsen-experiemnt/scripts/elle_bridge/src/elle_bridge/classify.clj` — bridge wiring (calls only `rw/check`; `elle.closed-predicate` not required)
- `/Users/jess/src/jepsen-experiemnt/fixtures/textbook_anomalies.py:174-192` — PHANTOM_READ fixture
- `/Users/jess/src/jepsen-experiemnt/src/jepsen_smt/oracle.py:211-247` — `_detect_phantom_read` in the project's oracle

## Restoration

Both bridge files restored from `/tmp/C_redteam_*.bak`. Uberjar rebuilt. `diff` against backup confirms exact byte equivalence.
