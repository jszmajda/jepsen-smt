# Set-Theoretic Adya Inference: Findings

This document tells the full arc of a research project that started as
a hallway question — *can set theory go further than Elle's graph
algorithms on the Adya isolation-inference problem?* — and ended in a
different place than it started: a constraint-based substrate that
exposes a **family of consistent stories** behind a predicate-bearing
observation, plus an **experiment-guider** that progressively narrows
that family by issuing targeted probes against a real database.

The original conversation between Jess Szmajda and Kyle Kingsbury
(Aphyr, creator of Jepsen and Elle) framed the question as a head-to-
head: SMT solver vs. cycle-detection on the same DSG. The honest answer
to that head-to-head is *no, not on its own ground* — set theory does
not "win" cycle detection, because the underlying inference problem is
informationally equivalent. But the constraint-based encoding turned
out to natively expose something Elle's graph approach does not: the
*ghost family* implied by an open-universe, predicate-bearing
observation. Once we built the API to expose it and a guider to narrow
it, the answer to a different and arguably more useful question — *can
set theory expose and narrow the family of stories consistent with a
predicate observation?* — is **yes, end-to-end against real PostgreSQL.**

## TL;DR

- **Original question (head-to-head DSG inference): answered partially.**
  E13, our Z3-based oracle, is type-correct, sound, and on every
  translatable case agrees with Elle's `closed-predicate`. The
  "set-theoretic advance over graph algorithms" framing did not survive
  cumulative review (`CRITIQUE_E13.md`, `REPORT_E13.md`): asking Z3
  "does some valid serial order exist?" is informationally identical
  to "is the DSG acyclic?". E13's predicate-coverage advantage over
  `closed-predicate` is real but is a *bridge-translator* gap, not an
  algorithmic one.
- **Pivot question (ghost-family characterization): answered
  affirmatively.** The constraint substrate naturally represents a
  family of consistent worlds; we built `extract_ghost_family` to
  expose it as structured data, a probe ranker to choose narrowing
  experiments, and a closed-loop demo against PostgreSQL REPEATABLE
  READ that converges in **one iteration** on the headline workload
  (family size 3 → 1, Shannon entropy 1.585 → 0.000 bits) and in
  **two iterations** on a 2-free-position adversarial case
  (family size 12 → 4 → 2; free positions 2 → 1 → 0).
- **What carried through:** 13 rounds of red-team review on E13 left
  the substrate sound; four parallel substrate-hardening teams
  (A/B/C/D) closed two further soundness gaps (H17 cross-tx
  INSERT/DELETE ordering and H18 pure-WRITE-on-insertable) before the
  guider was built on top of it.

## Project arc in three chapters

The work has three distinct chapters. Each chapter's evidence and
limitations are described below; later chapters build on earlier ones
without invalidating them.

### Chapter 1 — Type-correct oracle, hardened by 13 rounds of red-team

The first phase of the project built E13: an SMT-based isolation-
inference oracle that takes an Adya-style observation (skeleton +
reads + predicate-read result-sets + commit/abort flags) and emits a
verdict (RC / SI / SER / strict-SER / none) by encoding the consistency
constraints as a Z3 satisfiability query and returning the strongest
passing model. PG row-state semantics — INSERT, DELETE, the
WRITE-on-absent no-op — are baked in.

Empirical anchor (held into Chapter 3 unchanged):

| Classifier | Boundary corpus (47 hand-built cases at end of R13) |
|---|---|
| **E13** (SMT-based, ours) | **47 / 47** |
| Elle `closed-predicate` | agrees on every supported case except the documented value-phantom and lost-row gaps |
| Elle `rw-register` (default) | predicate-blind on most cases; defaults permissively |

| Property test | Result |
|---|---|
| Lattice monotonicity (`scripts/e13_lattice_property.py`) | 0 inversions / 10,000+ random cases |
| Key-relabeling differential (`scripts/e13_relabel_differential.py`) | 0 differentials / 10,000+ random cases |

| Generated phantom corpus (PG-RR + PG-RC, 120 histories) | Result |
|---|---|
| PG-RR (SI) | 0 phantoms detected by either checker (correct) |
| PG-RC | E13 vs cp: 2 disagreements remaining, both the documented value-phantom under `:all` |

The 13 sequential red-team rounds (`RED_TEAM_E13_ROUND1.md` through
`ROUND13.md`) each found a substantive bug in the encoder until R13
confirmed convergence. The 12 fixed bugs split:

- **Real PG-fidelity gaps** (R2, R3, R5, R6): empty `in_set` SQL
  (`predicate_to_sql(('in_set', _, ()))` emitted illegal `v IN ()`),
  multi-write same-key MVCC last-wins, WRITE-after-own-DELETE no-op,
  cross-tx W-D-W no-op.
- **Adversarial-input hardening** (R7-R12): the encoder shouldn't
  accept malformed observations even if real PG won't produce them.
  Round 11's structural fix (replace per-key loops with
  `_full_key_universe(sk, obs, tid, op_idx, observed_by_key)`) plus
  R12's extension to cross-tx-touched keys retired the out-of-range
  family in one shot.
- **Mostly synthetic** (R1, R4): pre-string-sentinel collisions
  retired by R6 (when `DELETE_SENTINEL` was migrated off integer `-1`).

Two property tests now serve as regression guards: lattice monotonicity
(`accept(strict-SER) ⊆ accept(SER) ⊆ accept(SI) ⊆ accept(RC)` over
random observations) and key-relabeling differential (an OOR-key-
relabeling produces an identical verdict — catches "uniform inflation"
bugs invisible to the lattice test).

**E13's encoding, in one paragraph.** For each observation, E13 emits
per-tx integer variables for `start_ts`, `commit_ts`, and `pos` (serial
position), plus per-read constraints. SI: each read sees the most-
recent committed write before the tx's snapshot point; predicate reads
check, for every key in the universe, that the visible value either
appears in the result set with matching predicate, or is absent and
doesn't match. SER: same, but ordering by serial position. Strict-SER:
SER plus real-time precedence on commit-before-start. RYOW: own-writes
short-circuit external visibility. Each consistency model becomes a Z3
satisfiability query; the strongest passing model is the verdict. A
`(k, v)` mismatch between two predicate reads of the same predicate in
the same tx unsatisfies the SI snapshot constraint directly — the
value-phantom case.

**Three documented divergences with Elle remain from this chapter:**

1. **Value-phantom under `:true`.** Two predicate reads of `:true`
   in the same tx return different `(k, v)` pairs (a value changed).
   E13 says read-committed (Adya PL-2L: snapshot must be consistent
   per-tx). cp says strict-serializable (membership-only phantom
   detection). Both internally consistent; E13 follows the textbook
   formalism more tightly. Real-world significance: applications
   using `SELECT *` care about value changes, not just row presence.
2. **Lost-row anomaly.** `r(k) = NULL` after a committed `w(k, 100)`
   on an initially-populated key. E13 says `(none)`; Elle says
   serializable. E13 is stricter against malformed observations.
3. **Intra-tx WRITE-after-DELETE.** `delete(k), w(k, v')` chains.
   E13 (post-R5) follows PG-UPDATE-no-op semantics; Elle's abstract
   Adya-WRITE always succeeds.

**Performance side-finding (small histories).** Per-classifier latency
on the 12-case version of the corpus: E13 42 ms total / 3.5 ms per
case; Elle 61.2 s total / 5.1 s per case. Amortizing JVM startup,
~280× per-case. Caveats: histories ≤3 tx; Z3's encoding grows with
`n_keys × n_txns × ops_per_tx`; Elle's graph algorithms have known
polynomial bounds; the crossover point is unmeasured.

### Chapter 2 — Pivot to ghost-family framing

Two cumulative reviews — `CRITIQUE_E13.md` (devil's advocate against
the central thesis) and `REPORT_E13.md` (post-mortem on what we
actually built) — clarified that twelve of the 13 R-rounds had been
*debugging the implementation against its own design intent* rather
than producing new evidence for the central "set theory beats graph
algorithms" claim. Z3 returns SAT iff a valid serial order exists,
which is equivalent to "DSG is acyclic" — same information, different
encoding. The "open-universe predicates" differentiator is a property
of Elle's `closed-predicate` *bridge translator*, not its algorithm.

Aphyr's bugbash 2026 brief "Paranormal Forms" — published mid-project
— named the problem we'd built substrate for: predicate-bearing
histories don't determine a single DSG. They determine a *family* of
DSGs parameterized by invisible-version assignments. Elle handles a
closed-world subset by enumeration; the open case (predicates that
imply the existence of unseen rows) is wide open. E13's existing SMT
encoding is, accidentally, a symbolic family representation.

The hypothesis register expanded with H11-H18:

- **H11**: predicate-coverage advance — E13 handles open-universe
  predicates that cp's translator returns `unsupported` for.
- **H12**: GhostFamily API — expose forced versions, free versions,
  per-isolation-level decomposition.
- **H13**: forced-version inferences are themselves useful evidence
  about a database's behavior.
- **H14**: an experiment guider can use the GhostFamily to propose
  follow-up workloads whose execution maximally narrows the family.
- **H14a**: probe ranker — Shannon-entropy-based information gain
  ranking over candidate probes.
- **H15**: set-theoretic algebra over predicate version-sets.
- **H16**: model counting (#SMT) yields a practical isolation-
  uncertainty measure.
- **H17**: cross-tx INSERT/DELETE ordering soundness gap surfaced
  during the H11 demo work.
- **H18**: pure-WRITE on insertable keys producing false-negatives
  in all four production checkers, surfaced by Team B's R3 audit.

Round 1 of parallel team work (Teams A/B/C/D) attacked H11, H15, H16,
H10 in isolation. Net effect: every team's claim survived in some
form; three of four were materially weakened or partially overturned;
H17 surfaced as a new soundness gap during Team A's work.

### Chapter 3 — Three-phase guider build

`PLAN_E13_GUIDER.md` structured the rest of the project as three
sequential phases: substrate hardening (Phase 1), guider tier
(Phase 2), wrap-up (Phase 3). Every claim went through an
**experimenter → red-teamer** turn; the orchestrator (`HYPOTHESES.md`
maintainer + dispatch) merged or escalated based on red-team verdicts.

#### Phase 1 — substrate hardening (Teams A/B/C/D, four rounds + R5 for Team B)

Two further soundness gaps closed in the production encoder
(`src/jepsen_smt/inference.py`):

- **H17 (cross-tx INSERT/DELETE ordering).** R2 fix attempt
  (`_insert_delete_pairs` Cartesian product) was overturned by the
  red-team as over-strict: false positives on real PG histories
  (probes 4b, 7, 9, 11). R3 narrowed to row-instance lifecycle
  filtering. R3 was still over-strict at SER level on 2/4 cases;
  R4 added a fourth filter `_has_downstream_observation` gating the
  pair constraint on whether some downstream tx actually observed
  the row instance. Final R4 verification: 56/56 boundary; lattice
  0 inversions on 125,000 cases; brute-force 0 under-strict on 1,800
  + 5,000 random cases (`RED_TEAM_H17_FIX_R4.md`).

  An honest residual: the encoder rejects strict-SER on some real-time
  shapes where cp accepts. Red-team analysis suggests this is
  cp under-detection, not encoder over-strictness — but it's a
  divergence either way, and we left it as a backlog item.

- **H18 (pure-WRITE on insertable keys).** Team B's R3 surfaced this
  as a side-finding while validating H16 counting: `_writers_of_key`
  / `_tx_effective_state` dropped pure-WRITE writers on keys some
  *other* tx INSERTs, producing false-negatives in all four production
  checkers. Smallest witness:
  ```python
  T0=INSERT(0,1); T1=WRITE(0,2); T2=r(0)=2
  ```
  Brute-force says SER=1 (T0 < T1 < T2 is the unique order). Pre-fix
  encoder returned False on all four levels. R4 fix attempt was
  overturned (false brute-force claim, RC regression on aborted-
  inserter, widened RYOW gap). R5 closed all three: propagated the
  H18 precondition to `check_rc`, added `_own_preceding_write_
  conditional` for reader-side RYOW, extended `_source_constraint_*`
  for cross-tx pure-WRITE-on-initially-populated with DELETE-eff-no-op.
  R5 red-team verified: 0 under-strict in 37,500 random cases at
  unseen seeds; 0 under-strict in 4,000 N∈{6,7} stress cases; 12/12
  hand-built adversarial witnesses (`RED_TEAM_H18_FIX_R5.md`).

Team C closed at R3 (H15 predicate-VSet algebra fixes). Team D closed
with backlog (H10 bridge faithfulness lint and harness validation).

Boundary corpus: 58/58 post-Phase-1 merge.

#### Phase 2 — guider tier (Team E, three rounds + rework)

**Round 1: GhostFamily API (H12).** `src/jepsen_smt/ghost_family.py`
exposes `extract_ghost_family(obs)` returning forced versions, free
versions (bounded enumeration), per-isolation-level decomposition,
family size, and unresolved positions. R1 returned PARTIAL with five
findings; E1' rework closed all five. R1' verified detection-power on
each fix and surfaced two carry-over limitations as known caveats: F2'
(`_candidate_filter` undercounts RC phantom candidates) and F5'
(partial-fill truncation can produce false-positive forced)
(`RED_TEAM_H12_GHOST_FAMILY_R1_PRIME.md`). Cross-validation: 29/29
boundary cases agree with `classify`.

**Round 2: probe ranker (H14a).** `src/jepsen_smt/experiment_guider.py`
implements three probe types and Shannon-entropy-based information-
gain scoring:

- **point-pin**: read a single free-position key. Maximum information
  per probe; collapses one ghost dimension.
- **predicate-split**: predicate query partitioning a free-set by a
  half-plane.
- **unresolved-point-pin**: targets `unresolved_versions` positions
  where R1's bounded enumeration didn't resolve.

R2 found three blocking issues: `attach_probe_to_skeleton` IndexError;
mock-execute didn't match schedule semantics; "conservative under-
promise" framing was wrong (estimate overshoots under correlated
ghosts). E2' rework closed all three and added the
`attach_probe_observation` companion helper. R2' verified all five fixes
and surfaced the snapshot-alignment design constraint that R3 needed
to address (`RED_TEAM_H14A_PROBE_RANKER_R2_PRIME.md`).

**Round 3: end-to-end demo (H14).** `scripts/h14_aphyr_demo.py` —
closed-loop against real PostgreSQL REPEATABLE READ. The Aphyr
literal example uses `WHERE n % 2 = 0`; our predicate vocabulary lacks
`mod`, so we approximated with `('range', 'v', 50, 100)`. E3 was
PARTIAL — plumbing worked but the family didn't narrow under PG-RC.
The experimenter diagnosed PG-RC's lack of snapshot constraints to
propagate. R3 red-team accepted the diagnosis and demonstrated
empirically that two changes close the loop: (1) switch to PG-RR (RC
has no snapshot constraints to narrow with), (2) use retroactive-
prepend as the merge step (reuses the existing
`_modify_observation_with_ghost_pin`). E3' rework implemented both;
R3' verified literally:

```
[iter 0] family_size=3, n_free=1, H=1.585 bits
         consistent_with: PASS strict-ser, ser, SI, RC

[iter 1] family_size=1, n_free=0, H=0.000 bits
         convergence_reason=resolved, iterations=1
```

Both Z3 invocations and 2 PG calls per loop run confirmed
(`RED_TEAM_H14_APHYR_DEMO_R3_PRIME.md`). The headline-case convergence
is not a one-iteration fluke: a deliberately constructed 2-free-
position workload iterates twice (`12 → 4 → 2` family sizes; `2 → 1
→ 0` free positions, ≥50% collapse per round).

The merge step is sound under counterfactual PG returns: a hypothetical
`200` produces `family_size=2, n_free=0`; an `ABSENT` produces
`family_size=0` (no consistent history); a contradictory `75` produces
`family_size=0` with all four levels FAIL (an isolation violation
report, not a narrowing — exactly the desired behavior).

## Hypothesis status table

Every hypothesis's current status with evidence reference. (`H_PRIME`
= `_R1_PRIME`-style red-team rework reports.)

| H  | Title                                                              | Status                              | Evidence                                                                 |
|----|--------------------------------------------------------------------|-------------------------------------|--------------------------------------------------------------------------|
| H0 | Set-theoretic SMT pushes past Elle on Adya inference               | WEAKENED → restated as H0'          | `CRITIQUE_E13.md`, `REPORT_E13.md`                                       |
| H0'| E13 is type-correct Adya-with-PG-row-state oracle, info-equivalent | SUPPORTED                           | 47/47 + property tests (Chapter 1)                                       |
| H1 | E13 sound (no false-positive consistent verdicts)                   | SUPPORTED                           | `RED_TEAM_E13_CORPUS.md`, lattice + brute-force                          |
| H2 | E13 complete (no false-negative)                                    | SUPPORTED post-H18                  | property tests + Phase 1 H18 fix                                         |
| H3 | E13 strictly more than `rw-register` on predicate workloads         | SUPPORTED                           | `RED_TEAM_PREDICATE_C.md`                                                |
| H4 | E13 covers more predicate languages than `closed-predicate`         | SUPPORTED                           | `e13_boundary_map.py`                                                    |
| H5 | E13 detects intra-tx value-change phantoms cp misses                | SUPPORTED                           | `:true` value-phantom case in boundary corpus                            |
| H6 | E13 faster than Elle on small-medium histories                      | SUPPORTED with caveats              | `scripts/e13_perf_scaling.py`                                            |
| H7 | INSERT/DELETE support handles true insert phantom                   | SUPPORTED                           | INSERT/DELETE rounds + boundary cases                                    |
| H8 | Phantom-driving harness produces intra-tx phantoms on PG-RC         | SUPPORTED                           | `RED_TEAM_PHANTOM_HARNESS.md`                                            |
| H9 | Larger generated corpus replicates findings                         | SUPPORTED                           | 120 diverse-corpus + 20,000+ property-test cases                         |
| H10| cp bridge translation faithful                                      | SUPPORTED with caveats              | `RED_TEAM_H10_BRIDGE_R4.md`                                              |
| H11| Predicate-coverage advance (open-universe predicates)               | SUPPORTED (restated from family)    | `RED_TEAM_H11_FAMILY.md`                                                 |
| H12| GhostFamily first-class API                                          | SUPPORTED                           | `RED_TEAM_H12_GHOST_FAMILY_R1_PRIME.md`                                  |
| H13| Forced-version inferences as evidence                                | OPEN (designed in but not exercised)| n/a                                                                       |
| H14| Experiment guider end-to-end                                         | SUPPORTED end-to-end                | `RED_TEAM_H14_APHYR_DEMO_R3_PRIME.md`                                    |
| H14a| Probe ranker (info-gain)                                            | SUPPORTED with named caveats        | `RED_TEAM_H14A_PROBE_RANKER_R2_PRIME.md`                                 |
| H15| VSet predicate algebra                                               | PARTIALLY SUPPORTED                 | `RED_TEAM_H15_VSET_R3.md`                                                |
| H16| Model counting / #SMT                                                | PARTIALLY SUPPORTED + restated      | `RED_TEAM_H16_COUNTING_R3.md`                                            |
| H17| Cross-tx INSERT/DELETE ordering gap                                  | FIXED (R4)                          | `RED_TEAM_H17_FIX_R4.md`                                                 |
| H18| Pure-WRITE on insertable keys                                        | FIXED (R5)                          | `RED_TEAM_H18_FIX_R5.md`                                                 |

Retired (overturned-then-replaced): the original "20× SMT-guided
generation speedup" became a 5× claim over a structurally-fair-random
baseline; the original "27/30 anti-dep cycles E13 detects that Elle
misses" became 24/30 with explicit framing about which cases are
bridge gaps vs. structural Elle limitations.

## End-to-end demo result (the headline number)

`scripts/h14_aphyr_demo.py`, run against PostgreSQL 17.6 REPEATABLE
READ on the live `jepsen_smt_redteam` database:

- **Initial observation** (after running the seed schedule against PG):
  ```
  report_level: strict-serializable
  forced (1):  snapshot of T0, key 0 -> 0
  free (1):    snapshot of T0, key 2 -> {0, 200}
  consistent_with: PASS strict-ser, ser, SI, RC
  family_size (SER orders): 3
  H = log2(3) = 1.585 bits
  ```
- **One probe iteration** (top-1 ranked probe = point-pin on (T0, k=2);
  schedule snapshot-aligned with T0; PG returns `r(2) = 0` because
  T2's commit hasn't propagated to T3's snapshot):
  ```
  forced (2):  snapshot of T0, key 0 -> 0
               snapshot of T0, key 2 -> 0
  free: (none)
  family_size (SER orders): 1
  H = log2(1) = 0.000 bits
  convergence_reason: resolved
  iterations executed: 1
  ```

Two PG calls per loop run (initial + probe). The probe runs against
real PG with snapshot timing manually aligned to T0's first stmt; PG
side-effects observed directly via `psql` confirmed T1 and T2's writes
were committed (`{0:0, 1:75, 2:200}` in the `kv` table after the run).

A 2-free-position adversarial case (4-tx workload where T0 has two
unresolved snapshot positions) iterates twice, with each iteration
collapsing one free position to forced (`free 2 → 1 → 0`,
`family_size 12 → 4 → 2`, `H 3.585 → 2.000 → 1.000` bits). The
≥50%-collapse-per-iteration criterion of H14 is met.

## Documented limitations

The headline result has caveats. Naming them honestly:

1. **Bounded enumeration in the GhostFamily extractor.** `free_versions`
   uses bounded value-space enumeration; the F5' carry-over from R1'
   means partial-fill truncation can mis-attribute a position to
   `forced` when the budget exhausts mid-enumeration. The F5 fix in
   R1' surfaces the all-rejected case via `unresolved_versions`, but
   programmatic consumers of `forced_at_level` / `free_at_level` don't
   see partial-fill notes. Workaround: increase budget for production
   use; for the demo workload the ghost spaces are small enough that
   budget=50 is uncoverage-free.

2. **Probe ranker's info-gain estimate is best-effort, not a lower
   bound.** Under correlated ghosts or naive scheduling the estimate
   can overshoot the actual entropy reduction (worked example in the
   R2 docstring: 3-of-4 SER-consistent → expected delta 0.918 bits
   vs. estimate 1.000 bits). The demo's "naive after-all" schedule
   produces *negative* actual narrowing — the snapshot-aligned
   schedule used in R3' is what makes the loop converge.

3. **Snapshot-aligned scheduling is hand-coded for the demo.**
   `attach_probe_with_snapshot_alignment` is correct for the
   predicate-only T0 in the Aphyr workload; generalizing to T0s with
   their own writes warrants re-verification. A future Phase would
   need a planner that picks probe timing automatically based on
   target-tx snapshot semantics.

4. **PG-RR-only demo.** PG read-committed has no snapshot constraints
   to propagate, so retroactive-prepend has nothing to narrow against.
   The closed loop is demonstrated under PG-RR; PG-RC would require
   either a different merge strategy (e.g., real-time edge inject) or
   a richer probe vocabulary.

5. **Aphyr's literal `mod` predicate is approximated by `range`.**
   Vocabulary lacks `mod`. Structural shape is preserved; specific
   arithmetic isn't. Closing this gap is a small extension to
   `predicate_matches` and `predicate_to_sql` plus a Z3 modulo
   constraint.

6. **`_candidate_filter` (F2' carry-over) excludes RC-valid phantom
   candidates from `per_level['read-committed']`.** A user querying
   "what's free under RC?" gets a strict undercount of RC-valid
   ghost candidates. Workaround: drop the filter at RC level (the F2'
   recommendation), or query `consistent_with` directly. Demo-correct,
   but per-level-honest only at SER and stronger.

7. **Soundness is empirical.** Property tests (H17 brute-force,
   H18 brute-force, lattice monotonicity, key-relabeling differential)
   cover ~50,000 random cases plus 58 boundary cases; we do not have
   a soundness proof.

## What this means for the original question

The hallway question — *can set theory go further than Elle's graph
algorithms on the Adya inference problem?* — is honest to answer in
two parts.

**On its original ground (head-to-head DSG inference): no, not
strictly.** Z3's "is some valid serial order satisfiable?" is the same
question as Elle's "is the DSG acyclic?". The 13 R-rounds debugged the
implementation against its own design intent (PG-fidelity gaps,
adversarial-input hardening), not the central thesis. The "open-
universe predicates" coverage advantage E13 has over `closed-predicate`
is a property of cp's bridge translator, not its algorithm.

**On the actually-useful ground (predicate-bearing observations as
ghost families): yes, end-to-end against real PostgreSQL.** The
constraint-based substrate naturally exposes the family of consistent
"stories" implied by an open-universe observation. The set-theoretic
machinery (predicate VSet algebra, ghost-family extraction, info-gain
ranking) is what makes the family addressable as a first-class object.
The closed loop converges on the headline workload in one iteration;
on a 2-free-position adversarial case in two iterations. The narrowing
comes from a real PG observation merged retroactively into the target
tx via the existing encoder primitive.

The honest reframing: *set-theoretic reasoning over predicate version-
sets adds something, but the something is **family-of-consistent-stories
characterization plus targeted narrowing**, not "smarter cycle detection
on a single graph".* The new framing has working evidence; the original
hallway framing did not, and we did not pretend otherwise.

## Open questions / next steps

This is a weekend-scale PoC that grew through 13+5+5 rounds of
adversarial review and a three-phase guider build. What would extend
the work:

- **Bigger generated corpora.** 58 boundary + 120 diverse-corpus +
  ~50,000 random property-test cases is enough for convergence within
  the existing harness, but a Hermitage-style curated corpus or a
  paper-grade benchmark would help externalize these claims. The
  guider's narrowing behavior on a 100-history corpus would let us
  measure the average iteration-to-convergence and the frequency of
  irreducible ambiguity.
- **Performance crossover measurement.** E13's encoding scales with
  `n_keys × n_txns × ops_per_tx`; closed-predicate uses graph
  algorithms with known polynomial bounds. The crossover point is
  unmeasured at scale. An honest comparison at 50-100 transactions
  would either substantiate or weaken the speedup claim from
  Chapter 1.
- **Richer probe types.** Current ranker has point-pin, predicate-
  split, unresolved-point-pin. Missing: real-time edge inject
  (a transaction whose `start_ns` lands in a specific window,
  forcing strict-SER constraints excluding reorderings); multi-key
  predicate probes that split orthogonal free dimensions.
- **Predicate vocabulary extension.** Add `mod`, `like`, `in`-with-
  parameter-binding. Aphyr's literal example becomes runnable
  without `range` approximation.
- **General snapshot-aligned scheduling.** Replace the hand-coded
  alignment helper with a planner that derives probe timing from
  target-tx snapshot semantics under whatever isolation level the
  SUT runs at.
- **Multi-clock distributed extension.** PLAN.md's E12 — Spanner-
  style commit-wait timing — is the natural next ground for
  ghost-family characterization beyond single-DB PostgreSQL.
- **Soundness proof.** Empirical convergence is not formal soundness.
  A pencil-and-paper proof that the encoder's accept-set is exactly
  the textbook accept-set for each level would close the
  property-test caveat permanently.
- **`dict(rows)` cross-cutting audit.** Team C's R3 left a backlog
  observation: 4 sites in `inference.py` and 2 in `counting.py` use
  `dict(rows)` patterns that collapse duplicate-key entries. No
  current corpus case hits the divergence, but a cross-cutting audit
  would close the latent bug.

## Honest framing

Chapter 1's headline numbers were defensible but defended a question
that had less in it than the original framing suggested. Chapters 2
and 3 reframed honestly: built a substrate, hardened it, exposed the
family, narrowed it, demonstrated the loop end-to-end. The final
result is *less ambitious* than "set theory beats graph algorithms"
and *more useful* than that framing implied. Predicate-bearing
isolation observations are inherently families of stories; treating
them as such — and narrowing them with targeted experiments against
the real database — is a capability Elle does not currently offer,
not because Elle's algorithms are wrong, but because Elle's `closed-
predicate` does not expose the family as a first-class output.

Specifically, after the full arc:

- E13 47/47 on the original boundary corpus; 58/58 after Phase 1
  added the H17/H18 regression cases.
- 0 cases where E13 is weaker than cp or rw-register across all
  corpora and 50,000+ property-test runs.
- `extract_ghost_family` cross-validates against `classify` on 29/29
  predicate-bearing boundary cases.
- The end-to-end loop converges on PG-RR in 1 iteration on the
  headline Aphyr-style workload; in 2 iterations on a 2-free
  adversarial case.
- The loop's regression test detects regressions: a no-op merge
  mutation causes the assertion to fail with `convergence_reason=
  no_progress`.
- All headline numbers reproduce literally on the committed code
  (`RED_TEAM_H14_APHYR_DEMO_R3_PRIME.md` performs full reproduction).

The project answers Kyle's hallway question with a reframed yes:
*set-theoretic reasoning over predicate version-sets exposes a
family of consistent stories that graph-cycle inference flattens, and
that family can be progressively narrowed by targeted probes against
a real database — demonstrated end-to-end against PostgreSQL.*
