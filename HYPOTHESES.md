# Hypothesis Register

Live registry of the project's claims, their evidence, and their
defensibility status. New hypotheses get added when made; existing
ones get updated as evidence accumulates or red-teams attack them.

## Status legend

- **OPEN** — not yet tested
- **UNDER ATTACK** — red-team review in progress
- **SUPPORTED** — evidence consistent with the hypothesis; survives review
- **WEAKENED** — qualifies the original framing; restated honestly
- **OVERTURNED** — original framing fails; the hypothesis is wrong as stated
- **PROVISIONAL** — partial evidence, more red-teaming pending

## Central thesis

### H0 — SMT-based set-theoretic inference can push past Elle's graph-cycle algorithms on Adya's isolation-inference problem
**Status:** WEAKENED (2026-05-02) — re-stated below as H0'.
**Original framing & evidence:**
- 47/47 textbook-correct on the boundary corpus
- Fair head-to-head with Elle's `closed-predicate`: agreement on every
  supported case except 2 documented divergences (value-phantom under
  `:true`, lost-row anomaly)
- Predicates outside cp's language (neq, gt, lt, range, in_set) — only
  E13 gives a verdict
- Lattice property test + relabel differential: 0 violations / 10 000+
  cases each
- 13-round adversarial red-team: converged at round 13
**Why weakened:** post-conversation 2026-05-02, two cumulative reviews
(`CRITIQUE_E13.md`, `REPORT_E13.md`) clarified that what we built is a
*type-correct constraint-based reimplementation* of Adya-with-PG-row-
state isolation inference, not a set-theoretic *advance* over graph-
cycle algorithms. E13 asks Z3 "does some valid serial order exist?" —
informationally identical to "is the DSG acyclic?" Twelve of the 13
red-team rounds debugged the implementation against its own design
intent (4 PG-fidelity gaps, 8 adversarial-input hardening) rather
than producing new evidence for the central thesis. The "open-
universe predicates" differentiator is an Elle bridge-translator gap,
not an algorithmic gap.
**Honest restatement:** see H0' below.

### H0' — E13 is a type-correct Adya-with-PG-row-state isolation oracle, equivalent in information to Elle's graph-cycle approach over single-DSG histories
**Status:** SUPPORTED.
**Evidence:** same as H0's original evidence above. Caveat: "equivalent
in information" applies to histories where the DSG is well-defined.
For predicate-bearing histories, the DSG is not well-defined (see H11
below); the family-of-DSGs frame distinguishes E13's substrate from
Elle's, but only if we expose the family as a first-class output —
which we currently don't.

## Method-level hypotheses

### H1 — E13's SMT encoding is sound (no false-positive verdicts of "consistent" on histories that aren't)
**Status:** PROVISIONAL — supported by red-team A which brute-force
enumerated serial orders and confirmed E13's UNSAT verdicts on the
30 corpus histories. SI-encoding boundary bug fixed (boundary-events-
distinct constraint added).
**Evidence:** `RED_TEAM_E13_CORPUS.md`, `RED_TEAM_PREDICATE_A.md`

### H2 — E13's SMT encoding is complete (no false-negative verdicts that miss real anomalies)
**Status:** PROVISIONAL — three RYOW false negatives caught and fixed.
SQL injection bug separately caught (not a soundness issue but a real
safety bug). Phantom-detector tuple-equality bug caught and fixed.
**Caveats:** Completeness is hard to verify without a known-anomaly
corpus larger than 12 cases.

### H3 — E13 covers strictly more cases than Elle's standard rw-register on predicate workloads
**Status:** SUPPORTED.
**Evidence:** rw-register has zero predicate support (verified by
exhaustive grep: `RED_TEAM_PREDICATE_C.md`). On every predicate-
bearing case in the boundary corpus, rw-register defaults to permissive.

### H4 — E13 covers strictly more predicate languages than Elle's closed-predicate
**Status:** SUPPORTED.
**Evidence:** closed-predicate handles `:true` / `[:= v]` / `[:mod m t]`.
E13 handles those plus `neq`, `gt`, `lt`, `range`, `in_set` (all
empirically tested in `e13_boundary_map.py`).

### H5 — E13 detects intra-tx value-change phantoms that closed-predicate misses
**Status:** SUPPORTED.
**Evidence:** `:true` predicate phantom test case where T0's two reads
return different value-sets but same membership. closed-predicate says
strict-ser; E13 says RC (correct under PL-2L). Cross-tx tests confirm
both classifiers handle correctly when the phantom is split across
transactions; the gap is intra-tx-specific.
**Caveats:** Closed-predicate's membership-only design is
self-consistent; whichever definition wins depends on real-world
application semantics. SQL `SELECT *` semantics align with E13.

### H6 — E13 is significantly faster than Elle on small-medium histories
**Status:** SUPPORTED.
**Evidence:** `scripts/e13_perf_scaling.py` shows 1449× raw speedup at
2-tx histories, 332× at 20-tx. Discounting JVM startup, ~54× at 20-tx
on classification work alone. E13 scales sublinearly with tx count
across the tested range.
**Caveats:** Small histories; crossover with Elle at larger inputs is
unmeasured.

## Outstanding hypotheses (under construction this session)

### H7 — E13 with insert/delete support correctly handles Adya's "true insert phantom" (row appearing or disappearing from the universe)
**Status:** OPEN. Requires implementing OpKind.INSERT / OpKind.DELETE.
Once implemented: test against closed-predicate's known insert-phantom
fixtures and against true insert-phantom cases.

### H8 — A phantom-driving harness can produce intra-tx phantoms on real PG-RC where the BEGIN-all-then-COMMIT-all driver cannot
**Status:** OPEN. RED_TEAM_PREDICATE_B confirmed the BEGIN-all driver
genuinely cannot drive phantoms (0/20 trials). Needs explicit-commit-
ordering driver. Hypothesis: real PG-RC will produce phantoms on
predicate workloads when commits are interleaved.

### H9 — A larger generated corpus (50-100 distinct histories with varied predicates) replicates the boundary-mapping findings statistically
**Status:** OPEN. Gated by H7 and H8.

### H10 — The closed-predicate bridge translation is faithful (no Elle-side bugs introduced by our translation that bias the comparison toward E13)
**Status:** OPEN. Standalone red-team review pending.

## New hypotheses (2026-05-02 strategic pivot)

Connection: per Aphyr's bugbash 2026 "Paranormal Forms" brief, predicate-
bearing histories don't determine a single DSG — they determine a *family*
of DSGs parameterized by invisible-version assignments. Elle handles a
closed-world subset by enumeration; the open case is wide open. E13's
existing SMT encoding is, accidentally, a symbolic family representation.
The pivot is to expose the family as the system's primary output, not its
inhabitedness.

### H11 — For predicate-bearing histories, the relevant object is the family-of-DSGs implied by candidate invisible-version assignments, not a single DSG
**Status:** OPEN — direct restatement of Aphyr's framing.
**Test:** find a small example where two distinct invisible-version
assignments yield DSGs with different cycle structure; show E13's
encoding admits both and that this distinction is operationally useful.

### H12 — E13 can produce a first-class GhostFamily output: forced versions, free versions, and per-isolation-level family acceptance
**Status:** OPEN — substrate exists, output API doesn't. Implementing
in `src/jepsen_smt/ghost.py` (sketched 2026-05-02 mid-conversation,
parked at user request to write down hypotheses first).
**Test:** on the Aphyr "even predicate returns empty" example, E13
returns forced-versions + free-versions + per-level family-consistency
that's strictly more informative than Elle's verdict.

### H13 — Forced-version inferences ("things that must be true") are themselves useful evidence about a database's behavior, beyond the L-legality verdict
**Status:** OPEN.
**Test:** find a real-world isolation question where the forced-version
analysis surfaces a guarantee or violation that the L-legality verdict
alone doesn't.

### H14 — An experiment guider can use the GhostFamily to propose follow-up workloads whose execution maximally narrows the family
**Status:** OPEN.
**Approach:** rank candidate probes (point-pin, predicate-slice, real-
time edge) by information gain over the family. Drive top-K via the
existing schedule-driven harness. Iterate.
**Test:** on a history with a non-trivial GhostFamily, the guider's
top-1 probe collapses ≥50% of free positions to forced; iteration
converges in a small number of rounds.

### H15 — Set-theoretic algebra over predicate version-sets is operationally tractable on real workloads
**Status:** OPEN. The most direct realization of "set theory beats
graphs" as Aphyr framed it. Operations: VSet intersection, projection,
complement, narrowing under additional observations.
**Test:** implement VSet operations symbolically (not via enumeration)
and demonstrate narrowing on cases where enumeration is intractable.

### H16 — Model counting (#SMT) over the SMT formula yields a practical isolation-uncertainty measure
**Status:** OPEN — closest to PLAN.md's E9. Substrate exists; we just
never asked Z3 the counting question.
**Test:** ApproxMC over E13's encoding; report `(k legal, n total)` per
isolation level on a small corpus.

## Hypotheses retired (overturned or made obsolete)

### Original Hypothesis (pre-fix): "20× speedup of SMT-guided generation over random workloads"
**Final status:** OVERTURNED then RESTATED as 5× over a structurally-
fair-random baseline. The original framing was an artifact of how
weak the original random was. Plus a separate bug surfaced: the SMT
solver wasn't actually steering; the test shape was hand-written.
After rebuilding the generator to put Z3 in the design loop, the 5×
held up. (See E1 catalog entry, `RED_TEAM_E1.md`.)

### Original Hypothesis: "27/30 anti-dep cycles E13 detects that Elle misses"
**Final status:** WEAKENED to 24/30 with explicit honest framing.
The original 30 was inflated by 7 duplicate skeletons; the dedupe
left 23 distinct. The framing implied a structural Elle limitation
when in fact our bridge was discarding realtime evidence. After
fixing the bridge to pass realtime info to Elle, gap shrank. The
honest claim — "for arbitrary-predicate / open-universe workloads,
E13 is the only oracle" — survives. (See `RED_TEAM_E13_CORPUS.md`.)

## How this register is maintained

- New hypotheses get added when claimed (e.g. when a finding is
  surfaced in conversation or in a journal entry)
- Status changes get logged with evidence references
- Red-team reviews update the status of relevant hypotheses
- Overturned hypotheses move to "retired" rather than getting
  deleted — the history of what we tried and what failed is itself
  evidence of how the project's understanding evolved

## Working pattern (2026-05-02 onward)

The orchestrator session (Claude + Jess) maintains this register and
dispatches work; it does **not** write project code directly. Code work
happens through paired subagent turns:

- **Experimenter turn.** Given a single hypothesis (H11, H12, …) and
  a scope, the experimenter designs the experiment, implements code,
  runs it, and reports results honestly. No iteration on its own
  output; one shot per turn. Output is a brief plus any committed
  artifacts.
- **Red-teamer turn.** Context-free agent given the experimenter's
  output and asked to overturn it via mutations / counter-examples /
  framing attacks. Returns SUPPORTS / WEAKENS / OVERTURNS / INCONCLUSIVE.

The orchestrator reads both, updates this register, and decides:
- **Expansion** — accept the experimenter's claim (with red-team
  caveats), advance to the next hypothesis or extend scope.
- **Ablation** — revert/restate the claim, restart the experimenter
  turn with a tightened scope or different framing.

This pattern is borrowed from the 13-round red-team loop on E13 itself,
generalized: every claim earns its place in the register only by
surviving an explicit attack. The orchestrator's job is to pick the
sharpest next hypothesis to stress, not to write the code.

In-flight artifacts that exist outside this pattern (e.g. the
`src/jepsen_smt/ghost.py` sketch produced 2026-05-02 in conversation)
should be treated as pre-experiment notes: not committed as final,
re-done properly via an experimenter turn before being claimed as
evidence for any hypothesis.

## Active teams (2026-05-02)

Four parallel teams, each running an experimenter → red-teamer cycle
in an isolated worktree. Orchestrator merges/cherry-picks after each
cycle and decides expansion vs. ablation.

### Team A — Ghost-family demonstration → API → utility
Sequential: H11 → H12 → H13.
- E1 (this round): build a minimal hand-crafted demonstration of H11.
  One small history where two distinct invisible-version assignments
  yield DSGs that differ in cycle structure under some isolation
  level. Output: short script + brief.
- R1: attack the demonstration. Is the difference real or cosmetic?
  Could the same effect emerge without family framing?

### Team B — Model counting / #SMT (H16)
Single hypothesis, single first turn.
- E1: prototype #SMT counting via ApproxMC over E13's existing
  encoding. Output: per-isolation-level count of consistent serial
  orders for the boundary corpus (or a subset).
- R1: attack the counting framework. Are the numbers meaningful? Does
  ApproxMC's approximation matter? Does counting distinguish anything
  L-legality already distinguishes?

### Team C — Predicate VSet algebra (H15)
Deepest of the four.
- E1: implement symbolic VSet operations (intersect, project,
  complement) over predicate version sets. Demonstrate narrowing on a
  case where naive enumeration would be intractable.
- R1: attack — is the symbolic encoding doing real work, or shadowing
  what Z3 already does implicitly? Edge cases that fail?

### Team D — Bridge faithfulness audit (H10)
Smallest scope.
- E1: take a fixed set of histories; drive both the project's bridge
  translation AND from-scratch Clojure histories with `clj`. Compare
  Elle verdicts. Quantify any divergence.
- R1: attack — is the audit's history sample representative? Bridge
  edge cases not covered?

### Sequencing
- Round 1: E1 turns for A, B, C, D dispatched in parallel (worktrees).
- Round 2: R1 turns for A, B, C, D dispatched in parallel after each
  E1 lands.
- Orchestrator updates register after each cycle; decides next move
  per team independently.
