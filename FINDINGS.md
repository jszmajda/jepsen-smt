# Set-Theoretic Adya Inference: Findings

## Bottom Line Up Front (BLUF)

This project produces a constraint-based substrate that takes an
Adya-style observation with predicate reads, exposes the **family of
hidden states** consistent with it as structured data, and demonstrates
end-to-end that targeted probes against a real database can collapse
that family on at least two SI-implementing systems (PostgreSQL-RR and
SQLite-WAL). It does **not** produce: a proof that set-theoretic
encoding strictly beats Elle's graph algorithms on shared DSG ground;
a general-purpose isolation-anomaly hunter; nor a Bayesian-narrowing
update over a posterior — the closed loop is more honestly described
as PG-disambiguating-among-pre-enumerated-candidates with one merge
primitive that is also the candidate-elimination check. What carried
through 13 + 5 rounds of red-team review is a sound encoder, a typed
GhostFamily API, a probe ranker, and one demonstrated narrowing loop
on a deliberately small workload — useful as foundation, not as
finished framework.

## Document overview

This document tells the full arc of a research project that started
from a hallway conversation between Jess Szmajda and Kyle Kingsbury
(Aphyr, creator of Jepsen and Elle). The conversation's original
framing — and the framing this document now reflects — was *can SMT
help close potentially open sets and identify database behavior in
meaningfully differentiated ways*, **not** "can SMT go faster than
Elle." An early hypothesis explored within Chapter 1 was about runtime
performance, and it survives only as a noted side-finding; the actual
research question all along was about *exposing structure that
graph-cycle inference flattens*. The arc lands on a constraint-based
substrate that exposes a **family of consistent stories** behind a
predicate-bearing observation, plus an **experiment-guider** that
narrows that family by issuing probes against a real database.

The honest answer to the original framing is partly yes, partly with
caveats: set-theoretic encoding does expose the open-universe family
of hidden states implied by a predicate-bearing observation in a way
Elle's `closed-predicate` does not surface as a first-class output.
The narrowing loop that uses that exposure runs end-to-end on real
PostgreSQL-RR and on real SQLite-WAL; both systems are SI for readers,
so this is a soft generalization rather than cross-paradigm proof.

## TL;DR

- **Original question (does SMT-based set theory help close open
  sets and differentiate DB behavior?): answered partially.** E13 is
  type-correct, sound on the boundary corpus, and on every
  translatable case agrees with Elle's `closed-predicate`. The
  "algorithmic advance" framing did not survive review
  (`docs/reviews/CRITIQUE_E13.md`, `docs/reviews/REPORT_E13.md`): Z3-SAT and DSG-acyclicity are
  informationally identical. E13's open-universe predicate-coverage
  advantage lives in a *bridge-translator* gap, not the algorithm.
- **Pivot (ghost-family characterization): yes, with caveats.**
  `extract_ghost_family` exposes the family as structured data; a
  probe ranker chooses narrowing experiments; the closed-loop demo
  against PostgreSQL REPEATABLE READ converges in **one iteration**
  on the headline workload (family size 3 → 1, H 1.585 → 0.000) and
  in **two iterations** on a 2-free-position adversarial case. A
  hostile critique (`docs/reviews/CRITIQUE_H14_DEMO.md`) sharpened the reading;
  see "Critique integration."
- **Cross-DB datapoint.** Same substrate ran unmodified on SQLite-WAL
  with byte-identical numbers (`docs/reviews/CROSS_DB_PORT.md`). Soft
  generalization — both are SI for readers.
- **What carried through:** 13 rounds of red-team review on E13;
  Phase-1 (Teams A–D) closed two further soundness gaps (H17
  cross-tx INSERT/DELETE ordering, H18 pure-WRITE-on-insertable)
  before the guider was built on top of it.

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

The 13 sequential red-team rounds (`docs/red-team/RED_TEAM_E13_ROUND1.md` through
`ROUND13.md`) each found a substantive bug in the encoder until R13
confirmed convergence. The 12 fixed bugs split into PG-fidelity gaps
(R2, R3, R5, R6: empty `in_set` SQL, multi-write same-key MVCC,
WRITE-after-own-DELETE no-op, cross-tx W-D-W no-op),
adversarial-input hardening (R7-R12: R11's structural fix replacing
per-key loops with `_full_key_universe(...)` plus R12's cross-tx
extension retired the out-of-range family in one shot), and
mostly-synthetic pre-sentinel collisions (R1, R4, retired by R6).
Two property tests now serve as regression guards: lattice
monotonicity (`accept(strict-SER) ⊆ accept(SER) ⊆ accept(SI) ⊆
accept(RC)`) and key-relabeling differential.

**E13's encoding, briefly.** For each observation, per-tx integer
variables for `start_ts`, `commit_ts`, `pos`. SI: reads see the
most-recent committed write before the tx's snapshot point;
predicate reads check, for every key in the universe, that the
visible value either appears in the result set with matching
predicate, or is absent and doesn't match. SER: same, ordered by
serial position. Strict-SER: SER plus real-time commit-before-start.
RYOW: own-writes short-circuit. A `(k, v)` mismatch between two
predicate reads of the same predicate in the same tx unsatisfies SI
directly — the value-phantom case.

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

**Why these divergences were left in the artifact (Item 3).** Each
has a principled reason for *not* being reconciled toward Elle, and
each principle is different:

- **Value-phantom under `:true`: definitional.** Adya PL-2L requires
  per-tx snapshot consistency including values; cp checks membership
  only. Reconciling toward Elle would soften E13's snapshot rule
  silently across every predicate case. Kept because the textbook
  formalism is load-bearing.
- **Lost-row anomaly: principled-strict.** `r(k) = NULL` after
  committed `w(k, 100)` is non-realizable under any standard
  isolation. E13 returning `(none)` is strictly correct; Elle's
  "serializable" under-detects malformedness. Going the other way
  would mean accepting unrealizable inputs.
- **Intra-tx WRITE-after-DELETE: semantic.** Real PG treats `UPDATE`
  on a deleted-in-same-tx row as a no-op; Adya-abstract WRITE always
  succeeds. PG fidelity chosen because Chapter-3 closed-loop testing
  needs the same row-state model PG enforces.

**Downstream impact.** None of the three materially shaped Chapter
2's pivot or Chapter 3's guider build. The pivot was driven by the
`docs/reviews/CRITIQUE_E13.md` / `docs/reviews/REPORT_E13.md` recognition that Z3-SAT and
DSG-acyclicity are informationally equivalent — a structural finding,
not about these divergences. For the guider: the WRITE-after-DELETE
rule (3) is *necessary* for the retroactive-prepend merge to be sound
on real-DB row-state. Divergence (1) feeds H5 and the H11 predicate-
coverage claim — an asset, not a liability. Divergence (2) is silent
in Chapters 2/3; no probe constructs a lost-row shape, and if one did
E13's `(none)` verdict would correctly surface it as a violation
report.

**Performance side-finding (small histories), historical only.** An
early hypothesis explored within Chapter 1 was whether SMT-based
inference might be *faster* than Elle on small histories. Per-
classifier latency on the 12-case version of the corpus: E13 42 ms
total / 3.5 ms per case; Elle 61.2 s total / 5.1 s per case.
Amortizing JVM startup, ~280× per-case. Caveats: histories ≤3 tx;
Z3's encoding grows with `n_keys × n_txns × ops_per_tx`; Elle's graph
algorithms have known polynomial bounds; the crossover point is
unmeasured. This finding is preserved because it's reproducible, but
it is **not** the project's central claim and was never the framing
of the original Aphyr conversation.

### Chapter 2 — Pivot to ghost-family framing

Two cumulative reviews — `docs/reviews/CRITIQUE_E13.md` (devil's advocate against
the central thesis) and `docs/reviews/REPORT_E13.md` (post-mortem on what we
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

#### Chapter 2's known-but-paused soundness gaps (Item 4)

By the end of Chapter 2 — meaning before Phase 1 of Chapter 3 fixed
them — two soundness gaps were known and explicitly *unaddressed*:

- **H17 (cross-tx INSERT/DELETE ordering)**, surfaced during Team A's
  H11 work. The encoder did not enforce that a `DELETE(k)` in tx A
  followed by `INSERT(k, v)` in tx B requires `commit(A) < start(B)`
  on the row instance; without that constraint some real-PG histories
  could appear consistent under SER when they should not.
- **H18 (pure-WRITE on insertable keys)**, surfaced during Team B's
  R3 audit while validating H16 model-counting. `_writers_of_key` /
  `_tx_effective_state` dropped pure-WRITE writers on keys some
  *other* tx INSERTs, producing false-negatives in all four
  production checkers. Smallest witness:
  `T0=INSERT(0,1); T1=WRITE(0,2); T2=r(0)=2`.

**Why we paused on these gaps at the end of Chapter 2 instead of
dropping into encoder-fix mode immediately.** Three reasons:
(1) the pivot was the bigger event — diving into encoder fixes would
have stalled the structural replanning and risked re-anchoring to
"make E13 stronger" instead of "expose what E13 enables";
(2) both gaps were soundness-narrowing (false-negatives), not
soundness-breaking on the planned demo workload — the substrate was
sound for the planned demo even unfixed, confirmed empirically before
the pause; (3) `docs/plans/PLAN_E13_GUIDER.md` allocated Phase 1 (Teams A–D in
parallel) as the dedicated substrate-hardening tier, so folding
H17/H18 into that phase let them be red-teamed under the same rigor
as every Chapter-2 hypothesis instead of patched ad-hoc.

**How Phase 1 of Chapter 3 addressed them.**

- **H17 → Team A R4.** R2's first attempt (Cartesian-product over
  `_insert_delete_pairs`) was overturned as over-strict. R3 narrowed
  to row-instance lifecycle filtering but remained over-strict at SER
  on cases 52/53. R4 added `_has_downstream_observation` as a fourth
  filter, gating the pair constraint on whether some downstream tx
  actually observed the row instance — narrowing H17 to *strict-SER
  only via the downstream-observation gate*. Verified: 56/56
  boundary, 0 lattice inversions on 125,000 cases, 0 brute-force
  under-strict on 1,800 + 5,000 random cases (`docs/red-team/RED_TEAM_H17_FIX_R4.md`).
- **H18 → Team B R5.** R4 was overturned on three grounds. R5 closed
  the gap with `_tx_conditional_write_value`, extended
  `_source_constraint_*` for cross-tx pure-WRITE-on-initially-
  populated with DELETE-eff-no-op, and `_own_preceding_write_
  conditional` for reader-side RYOW. Verified: 0 under-strict in
  37,500 random cases at unseen seeds, 4,000 N∈{6,7} stress cases,
  12/12 hand-built adversarial witnesses (`docs/red-team/RED_TEAM_H18_FIX_R5.md`).

**Gaps that remained even after Phase 1.**

- **H17 R4 residual on cases 52/53.** Encoder rejects strict-SER on
  some real-time shapes where cp accepts. Red-team analysis suggests
  this is cp under-detection rather than encoder over-strictness, but
  it is a divergence either way. Backlog.
- **R3' I-1/I-2/I-3 GhostFamily minor findings.**
  `docs/red-team/RED_TEAM_H12_GHOST_FAMILY_R1_PRIME.md` carries F2'
  (`_candidate_filter` undercounts RC phantom candidates), F5'
  (partial-fill truncation can produce false-positive forced labels
  under tight budgets), and minor per-level decomposition
  inconsistencies. The demo workload triggers none of them, but
  programmatic consumers of `forced_at_level['read-committed']` will
  see undercounts.
- **`dict(rows)` audit.** Team C's R3 left 4 sites in `inference.py`
  and 2 in `counting.py` using `dict(rows)` patterns that collapse
  duplicate-key entries. No corpus case currently exercises the
  divergence.

### Chapter 3 — Three-phase guider build

`docs/plans/PLAN_E13_GUIDER.md` structured the rest of the project as three
sequential phases: substrate hardening (Phase 1), guider tier
(Phase 2), wrap-up (Phase 3). Every claim went through an
**experimenter → red-teamer** turn; the orchestrator (`HYPOTHESES.md`
maintainer + dispatch) merged or escalated based on red-team verdicts.

#### Phase 1 — substrate hardening (Teams A/B/C/D, four rounds + R5 for Team B)

Phase 1 closed the H17/H18 soundness gaps described in Chapter 2's
"known-but-paused" section above. The narrative there names the
mechanism (Team A R4 narrowing H17 to strict-SER via the
downstream-observation gate; Team B R5 closing H18 through
`_tx_conditional_write_value` + `_source_constraint_*` +
`_own_preceding_write_conditional`) and the residuals (cp-vs-encoder
strict-SER on cases 52/53; F2'/F5' GhostFamily caveats; `dict(rows)`
backlog). Full reproduction in `docs/red-team/RED_TEAM_H17_FIX_R4.md` and
`docs/red-team/RED_TEAM_H18_FIX_R5.md`.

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
(`docs/red-team/RED_TEAM_H12_GHOST_FAMILY_R1_PRIME.md`). Cross-validation: 29/29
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
to address (`docs/red-team/RED_TEAM_H14A_PROBE_RANKER_R2_PRIME.md`).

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
(`docs/red-team/RED_TEAM_H14_APHYR_DEMO_R3_PRIME.md`). The headline-case convergence
is not a one-iteration fluke: a deliberately constructed 2-free-
position workload iterates twice (`12 → 4 → 2` family sizes; `2 → 1
→ 0` free positions, ≥50% collapse per round).

The merge step is sound under counterfactual PG returns: a hypothetical
`200` produces `family_size=2, n_free=0`; an `ABSENT` produces
`family_size=0` (no consistent history); a contradictory `75` produces
`family_size=0` with all four levels FAIL (an isolation violation
report, not a narrowing — exactly the desired behavior).

#### Critique integration (Item 5)

A hostile context-free critique of the H14 demo was authored after
Phase 2 closed: `docs/reviews/CRITIQUE_H14_DEMO.md`. Its strongest finding is §1;
other strong findings are §3, §6, §9, §10. This section walks
through each, conceding or rebutting honestly.

**§1 — load-bearing: the merge IS the candidate-elimination check.**
Conceded. `_modify_observation_with_ghost_pin` is the same primitive
`extract_ghost_family` uses internally to enumerate candidates
(`ghost_family.py:467` and `h14_aphyr_demo.py:456`). The critique's
empirical replication — running the merge on the PG-returned value 0
*without calling PG* and getting `family_size=1` — reproduces. The
demo's narrowing is therefore **not** Bayesian update over a
posterior; it is candidate-enumeration self-elimination,
parameterized by which pre-enumerated candidate PG names as
committed. Picking framing (a) from the prompt's two options: *the
closed loop is "ask PG for the value, then assert that candidate is
forced."* That is still useful — PG-disambiguation among enumerated
candidates is real work — but the Shannon-entropy machinery
(`log2(family_size)`) is best read as a *label on candidate
cardinality*, not as probability mass over hidden states. The ranker
docstring already concedes "best-effort approximate, NOT a lower
bound"; this document now says so directly. Additionally: the
schedule-faithful alternative `attach_probe_observation` narrows
nothing (replication shows `family_size 3 → 6`); the demo works
because retroactive-prepend propagates an SI snapshot constraint
into T0, and that propagation is sound on read-only target txs under
SI — verified by R3'.

**§2 — merge as narrative device. Partly conceded.** Conceded: the
merge throws away the probe's tid=3 and prepends the read into T0's
op list, so the resulting `Observation` is a counterfactual rewrite.
Conceded: soundness was verified only on this workload / schedule /
isolation. Rebutted in part: the alternate-PG-return audit's
behavior (`ABSENT` → `family_size=0`; `75` → all-FAIL) is the correct
behavior for a *consistency check*, which is what the merge is under
framing (a). "Refuses to update the prior" only bites if the prior
is probabilistic; under candidate-enumeration semantics those are
the right verdicts.

**§3 — family/H non-monotonic at convergence. Conceded.** The 2-free
adversarial case ends at `family_size=2, n_free=0`. `family_size`
and `n_free` are different metrics; the headline "H 1.585 → 0.000"
lives on family size while the stop condition lives on `n_free=0`.
The framework converges when there are no more free per-key snapshot
positions to probe, even if SER-permutation ambiguity remains.
Distinguishing residual permutations would require real-time edge
probes; the ranker does not emit those.

**§4 — `mod` vs. `range` is brand transfer. Mostly conceded.** The
demo workload's ambiguity space is bounded by the observation's own
writes (`{0, 25, 50, 75, 100, 200, ABSENT}`); the
`enumeration_budget=50` is never approached. Aphyr's literal
`n % 2 = 0` would exercise the dense-ghost regime the substrate
claims to enable. The demo is "structural shape preserved, density
not preserved" — not "Aphyr-equivalent." Rebutted narrowly: the
substrate *does* enumerate over unbounded value spaces when given
one (`_auto_value_space` is overridable), so the limitation is in
the demo's parameterization, not the substrate.

**§5 — PG-RR-only is foundation, not footnote. Promoted to
headline.** Demo runs on one DB, one isolation, one workload, one
probe type, one hand-coded snapshot-alignment helper. Promoted from
limitation #4 to a headline scoping note. The cross-DB datapoint
below is the first generalization step.

**§6 — 29/29 cross-validation tests `dict.copy()`. Conceded.**
`consistent_with = dict(base_verdict.per_model)` literally copies
the verdict, so `family.consistent_with == classify().per_model` is
`X == X`. The 29/29 validates the trivially-true sub-property and
**does not validate** `forced_versions`/`free_versions`/per-level
decomposition. We strike "29/29 cross-validation" as evidence for
forced/free correctness; it remains evidence only that
`consistent_with` mirrors `classify`. An independent permutation ×
per-perm snapshot oracle is the right validation; in "Open
questions."

**§7 — ranker has nothing to rank on the headline workload.
Conceded narrowly.** With one free position, point-pin and
predicate-split both score 1.0 bit. "The ranker chose well" reduces
to "the only probe that could collapse the free position did so."
The ranker's load-bearing claim is *the architecture supports
info-gain ranking over multiple probe types*, not *the ranker has
been calibrated on diverse workloads*.

**§8 — mutation-kill is one-bit. Conceded.** R3' executed one
mutation (`merged_obs = obs`) and showed it fails. A mutation that
hard-codes `(T0, k=2) → 0` regardless of PG return would pass. The
regression guards against no-progress on the headline workload, not
the merge primitive's full contract. Mutation-test battery in "Open
questions."

**§9 — R3 red-team authored the fix. Conceded.** R3 red-team
diagnosed E3's PG-RC failure, specified the two-change architecture
(switch to PG-RR; use retroactive-prepend), and E3' implemented it.
`docs/plans/PLAN_E13_GUIDER.md:204-207` caps each Phase-2 team at "R3 + one
rework"; the demo converged on the rework round, not on an
unattacked clean pass. Honest reading: the architecture works
because a competent reviewer specified it, and the cap meant the
framework was accepted when an architecture could be made to narrow,
not when one survived attack without modification. Fresh red-team
agent against the H14 substrate is in "Open questions."

**§10 — framing overshoots code. Mostly conceded.** "End-to-end
against real PostgreSQL" → two PG calls on one workload. "Family of
consistent stories" → small enumerated list. "Set-theoretic
reasoning over predicate version-sets" → bounded enumeration with
per-candidate encoder calls (the demo does not invoke `vset.py`, so
the "set-theoretic" descriptor borrows from a sibling module the
demo does not call). "Targeted experiments against the real
database" → one point-read at one specific instant. We have toned
this language down throughout. The core technical claims survive
(typed ghost family, one probe collapses the headline workload's
free positions, same code runs unchanged on a second SI DB). The
*framing* claim "experiment guider for predicate-bearing isolation
testing" overshoots what one converged workload supports. Honest
ceiling: *a closed loop on one workload at one isolation level on
two SI DBs with one probe type and one merge primitive.*

#### Cross-DB port (`docs/reviews/CROSS_DB_PORT.md`)

After the demo converged on PG-RR, we ported it to SQLite WAL with
zero changes to the GhostFamily extractor, the encoder, the probe
ranker, the merge primitive, the snapshot-alignment helper, the
schedule, or the workload. Two additive pieces of code:
`run_sqlite_scheduled` in `src/jepsen_smt/harness.py` (~135 lines)
mirroring `run_postgres_scheduled`, and `scripts/h14_sqlite_demo.py`
parallel to `scripts/h14_aphyr_demo.py`. Result: byte-identical
narrowing on a different SUT.

|                  | PG-RR | SQLite WAL |
| ---------------- | ----- | ---------- |
| Initial fam_size | 3     | 3          |
| Initial H_before | 1.585 | 1.585      |
| Iterations       | 1     | 1          |
| Final fam_size   | 1     | 1          |
| Final H          | 0.000 | 0.000      |
| Probe-observed v | 0     | 0          |

**Honest framing: SOFT generalization.** SQLite WAL and PG-RR both
implement SI for readers; both take the read snapshot at the first
read and hold it stable across concurrent commits. The substrate
depends on *exactly that* SUT-level property, so it carries over
cleanly. The port establishes that (1) the substrate is SUT-agnostic
across independent SI codebases (WAL writer-lock vs. MVCC), (2) the
schedule-driven harness pattern is portable, (3) the narrowing claim
doesn't depend on PG-specific semantics beyond first-read snapshot.

**What the port does NOT show.** Harder generalizations deferred:
MySQL/MariaDB consistent-read RR has phantom-row anomalies PG-RR
doesn't (~250 MB brew install, not attempted); CockroachDB SSI uses
HLC-driven timestamps and the snapshot-alignment helper would need
"snapshot point = HLC at tx start" rather than "first-SELECT" (~200
MB brew install, not attempted). A non-SI port is the test of
generalization vs. PG-RR-specificity; SQLite-WAL is too similar to
PG-RR to count as one. The cross-DB datapoint moves the H14
narrowing claim from "works on one SI implementation" to "works on
at least two independent SI implementations with first-read snapshot
timing." Generalization datapoint, not generalization proof.

## Hypothesis status table

Every hypothesis's current status with evidence reference. (`H_PRIME`
= `_R1_PRIME`-style red-team rework reports.)

| H  | Title                                                              | Status                              | Evidence                                                                 |
|----|--------------------------------------------------------------------|-------------------------------------|--------------------------------------------------------------------------|
| H0 | Set-theoretic SMT differentiates DB behavior on open predicate sets| RESTATED as H0' (algorithmic supremacy framing dropped) | `docs/reviews/CRITIQUE_E13.md`, `docs/reviews/REPORT_E13.md`                                       |
| H0'| E13 is type-correct Adya-with-PG-row-state oracle, info-equivalent | SUPPORTED                           | 47/47 + property tests (Chapter 1)                                       |
| H1 | E13 sound (no false-positive consistent verdicts)                   | SUPPORTED                           | `docs/red-team/RED_TEAM_E13_CORPUS.md`, lattice + brute-force                          |
| H2 | E13 complete (no false-negative)                                    | SUPPORTED post-H18                  | property tests + Phase 1 H18 fix                                         |
| H3 | E13 strictly more than `rw-register` on predicate workloads         | SUPPORTED                           | `docs/red-team/RED_TEAM_PREDICATE_C.md`                                                |
| H4 | E13 covers more predicate languages than `closed-predicate`         | SUPPORTED                           | `e13_boundary_map.py`                                                    |
| H5 | E13 detects intra-tx value-change phantoms cp misses                | SUPPORTED                           | `:true` value-phantom case in boundary corpus                            |
| H6 | E13 faster than Elle on small-medium histories                      | SUPPORTED with caveats              | `scripts/e13_perf_scaling.py`                                            |
| H7 | INSERT/DELETE support handles true insert phantom                   | SUPPORTED                           | INSERT/DELETE rounds + boundary cases                                    |
| H8 | Phantom-driving harness produces intra-tx phantoms on PG-RC         | SUPPORTED                           | `docs/red-team/RED_TEAM_PHANTOM_HARNESS.md`                                            |
| H9 | Larger generated corpus replicates findings                         | SUPPORTED                           | 120 diverse-corpus + 20,000+ property-test cases                         |
| H10| cp bridge translation faithful                                      | SUPPORTED with caveats              | `docs/red-team/RED_TEAM_H10_BRIDGE_R4.md`                                              |
| H11| Predicate-coverage advance (open-universe predicates)               | SUPPORTED (restated from family)    | `docs/red-team/RED_TEAM_H11_FAMILY.md`                                                 |
| H12| GhostFamily first-class API                                          | SUPPORTED                           | `docs/red-team/RED_TEAM_H12_GHOST_FAMILY_R1_PRIME.md`                                  |
| H13| Forced-version inferences as evidence                                | OPEN (designed in but not exercised)| n/a                                                                       |
| H14| Experiment guider end-to-end                                         | SUPPORTED on 1 workload × 2 SI DBs (PG-RR + SQLite-WAL); see Critique integration §1, §10 | `docs/red-team/RED_TEAM_H14_APHYR_DEMO_R3_PRIME.md`, `docs/reviews/CROSS_DB_PORT.md`, `docs/reviews/CRITIQUE_H14_DEMO.md` |
| H14a| Probe ranker (info-gain)                                            | SUPPORTED with named caveats; reframed as "log2-cardinality label" not Bayesian narrowing | `docs/red-team/RED_TEAM_H14A_PROBE_RANKER_R2_PRIME.md`, `docs/reviews/CRITIQUE_H14_DEMO.md` §1, §3, §7      |
| H15| VSet predicate algebra                                               | PARTIALLY SUPPORTED                 | `docs/red-team/RED_TEAM_H15_VSET_R3.md`                                                |
| H16| Model counting / #SMT                                                | PARTIALLY SUPPORTED + restated      | `docs/red-team/RED_TEAM_H16_COUNTING_R3.md`                                            |
| H17| Cross-tx INSERT/DELETE ordering gap                                  | FIXED (R4)                          | `docs/red-team/RED_TEAM_H17_FIX_R4.md`                                                 |
| H18| Pure-WRITE on insertable keys                                        | FIXED (R5)                          | `docs/red-team/RED_TEAM_H18_FIX_R5.md`                                                 |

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

Headline result caveats:

1. **Bounded enumeration in the GhostFamily extractor.** F5'
   carry-over: partial-fill truncation can mis-attribute a position
   to `forced` when budget exhausts mid-enumeration. Workaround:
   increase budget; for the demo, budget=50 is undercount-free.
2. **Probe ranker's info-gain estimate is best-effort, not a lower
   bound.** Under correlated ghosts the estimate can overshoot
   actual entropy reduction. Naive scheduling can produce *negative*
   narrowing; the demo's snapshot-aligned schedule is what makes the
   loop converge.
3. **Snapshot-aligned scheduling is hand-coded for the demo.** Correct
   for the predicate-only T0 in the Aphyr workload; T0s with their
   own writes warrant re-verification.
4. **PG-RR-only demo (now headline scope, see Critique §5).** PG-RC
   has no snapshot constraints to propagate. Closed loop demonstrated
   under PG-RR and SQLite-WAL.
5. **Aphyr's literal `mod` predicate is approximated by `range`.**
   Structural shape preserved; density not preserved. See Critique §4.
6. **`_candidate_filter` (F2' carry-over) excludes RC-valid phantom
   candidates from `per_level['read-committed']`.** Workaround: drop
   the filter at RC level, or query `consistent_with` directly.
7. **Soundness is empirical.** ~50,000 random property-test cases
   plus 58 boundary cases; no soundness proof.
8. **The merge primitive IS the candidate-elimination check.**
   `_modify_observation_with_ghost_pin` is reused by both the merge
   step and `extract_ghost_family` internally. Closed-loop narrowing
   is candidate-enumeration self-elimination parameterized by PG's
   selection — not Bayesian narrowing. See Critique §1.
9. **29/29 cross-validation is a tautology** for `consistent_with`
   (`dict.copy` of `classify().per_model`); does NOT validate
   forced/free/per-level decomposition. See Critique §6.
10. **H14 regression test is one workload, one mutation.** R3'
    confirmed `merged_obs = obs` fails; a hard-coded
    `(T0, k=2) → 0` would pass. Mutation battery is open work.
    See Critique §8.
11. **Phase-2 R3 was scheduled-cap convergence, not unattacked-pass
    convergence** (`docs/plans/PLAN_E13_GUIDER.md:204-207`). Demo converged on
    the E3' rework round after R3 red-team specified the
    architecture. See Critique §9.

## What this means for the original question

The original Aphyr conversation framed the question as *can SMT help
close potentially open sets and identify database behavior in
meaningfully differentiated ways*. Three-part answer:

**On algorithmic supremacy (a hypothesis explored but not the original
framing): no.** Z3's "is some valid serial order satisfiable?" is
informationally identical to Elle's "is the DSG acyclic?". The
"open-universe predicates" coverage advantage over `closed-predicate`
lives in cp's bridge translator, not the algorithm. The "go faster"
side-finding from Chapter 1 is reproducible on small histories but
is not load-bearing to central claims.

**On exposing structure (the actual original framing): partly.** The
substrate exposes a typed `GhostFamily` object — forced versions,
free versions, per-level decomposition, family size, unresolved
positions — for any predicate-bearing observation. Elle's
`closed-predicate` does not surface this as a first-class output.
The technical content: *the substrate gives the open-universe family
of hidden states as structured data*, cross-validated against the
encoder verdict on `consistent_with` (forced/free decomposition is
**not** independently cross-validated; see Critique §6).

**On targeted narrowing against real DBs: demonstrated on a small
specification.** Closed loop converges on the headline workload in
one iteration on PG-RR; in two iterations on a 2-free adversarial
case; on SQLite-WAL with byte-identical numbers. Best read as *ask
PG which of the pre-enumerated candidates committed; ratify the
selection if consistent, refuse otherwise.* Specification: one DB
family (SI for readers), one isolation level per DB, one workload,
one probe type, one snapshot-alignment helper.

The honest reframing: *set-theoretic reasoning over predicate
version-sets adds **family-of-consistent-stories characterization as
a first-class output, plus targeted narrowing on small workloads
against SI databases**.* It does not add algorithmic supremacy over
Elle; it does not add Bayesian posterior update; it does not add an
automated framework for arbitrary DBs at arbitrary isolation levels.
The framing claim "experiment guider for predicate-bearing isolation
testing" overshoots what one converged workload on two SI DBs
supports.

## Open questions / next steps

This is a weekend-scale PoC that grew through 13+5+5 rounds of
adversarial review and a three-phase guider build. What would extend
the work, in roughly increasing cost:

- **Independent ground-truth oracle for forced/free decomposition.**
  The 29/29 `consistent_with` check is a tautology (`dict.copy`); a
  permutation × per-perm snapshot evaluation oracle on 5+
  predicate-bearing corpus cases would make cross-validation
  non-trivial. Critique §6.
- **`mod` predicate implementation.** Aphyr's literal `n % 2 = 0`
  exercises a dense-ghost regime our `range` approximation collapses
  to small enumerated sets. Critique §4.
- **Mutation-test battery for the merge primitive.** Current
  regression catches one mutation. A battery (hard-code value, drop
  PG return, write wrong key, degrade snapshot alignment) tests the
  primitive's contract. Critique §8.
- **Multi-probe-rank workload.** Construct a workload where
  point-pin and predicate-split have materially different gains so
  the ranker has something to discriminate. Critique §7.
- **Schedule-faithful merge investigation.** Whether any sound merge
  primitive other than retroactive-prepend can fold
  schedule-faithful probe evidence into the family is open. Critique §1.
- **Richer probe types.** Real-time edge inject; multi-key predicate
  probes that split orthogonal free dimensions.
- **General snapshot-aligned scheduling.** Replace the hand-coded
  alignment helper with a planner that derives probe timing from
  target-tx snapshot semantics under whatever isolation level the
  SUT runs at.
- **MySQL / CockroachDB ports.** Test whether non-SI or
  HLC-timestamped DBs invalidate the alignment helper, or just
  reshape the ambiguity. Both ~200-250 MB brew installs deferred.
- **Bigger generated corpora.** 58 boundary + 120 diverse-corpus +
  ~50,000 random property-test cases is enough for convergence
  within the existing harness; a Hermitage-style curated corpus
  would externalize these claims. Average iteration-to-convergence
  and frequency of irreducible ambiguity on a 100-history corpus.
- **Performance crossover measurement.** Encoder scales with
  `n_keys × n_txns × ops_per_tx`; cp uses graph algorithms with
  known polynomial bounds. Crossover point unmeasured at scale.
- **Multi-clock distributed extension.**`docs/plans/PLAN.md`'s E12 (Spanner-
  style commit-wait timing) is the natural next ground.
- **Soundness proof.** Pencil-and-paper proof that the encoder's
  accept-set is exactly the textbook accept-set for each level
  would close the property-test caveat permanently.
- **`dict(rows)` cross-cutting audit.** 4 sites in `inference.py`,
  2 in `counting.py`. No corpus case currently exercises the
  divergence.
- **Fresh red-team agent against H14 substrate.** No exposure to
  rounds 1–3, one-week budget. If no new substantive finding
  emerges, Phase-2 convergence becomes plausible rather than
  scheduled. Critique §9.

## Honest framing

Chapter 1's numbers were defensible but defended a hypothesis with
less in it than its early framing suggested. Chapters 2 and 3
reframed: substrate, hardened, family exposed, narrowed on a small
workload, loop demonstrated on two SI DBs. The result is narrower
than "set theory beats graph algorithms" and narrower than
"experiment guider for predicate-bearing isolation testing" — a
working core, not a finished framework.

After the full arc:

- E13 47/47 on the original boundary corpus; 58/58 after Phase 1
  added H17/H18 regression cases.
- 0 cases where E13 is weaker than cp or rw-register across all
  corpora and 50,000+ property-test runs.
- `extract_ghost_family` cross-validates `consistent_with` against
  `classify` on 29/29 predicate-bearing boundary cases.
  Forced/free/per-level decomposition is NOT independently
  cross-validated (Critique §6).
- End-to-end loop: 1 iteration on the headline workload (PG-RR and
  SQLite-WAL, byte-identical); 2 iterations on a 2-free adversarial
  case.
- All headline numbers reproduce literally
  (`docs/red-team/RED_TEAM_H14_APHYR_DEMO_R3_PRIME.md`; `docs/reviews/CROSS_DB_PORT.md`).

Narrowed yes to the original Aphyr question: *set-theoretic
reasoning over predicate version-sets exposes a family of consistent
stories that graph-cycle inference flattens; on a small workload
class — read-only target txs under SI-for-readers, with point-pin
probes — that family can be collapsed by asking the real database
which pre-enumerated candidate committed. Demonstrated on PG-RR and
SQLite-WAL; generalization beyond SI-with-first-read-snapshot timing
is open work.*
