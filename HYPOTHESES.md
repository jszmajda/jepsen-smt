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
**Status:** SUPPORTED with caveats (2026-05-02, Team D round 1; R2 ablation 2026-04-27).
**Evidence:** 12/12 boundary cases match on strongest-consistency for both
rw-register and closed-predicate (`H10_BRIDGE_AUDIT.md`); 12/12 anomaly-
type sets match; 12+4 adversarial probes match. Time-reversal probe
confirms the post-2026-04-26 realtime-passing fix is intact.
**Red-team verdict:** SUPPORTS_CLAIM (`RED_TEAM_H10_BRIDGE.md`). Mutation
testing: 4/5 mutation classes caught directly by the 12-case audit; 1/5
(drop `:time` from `build-cp-history`) caught only by probe 11. So the
realtime sub-claim depends on the probe, not on the main 12 cases.
**R1 caveats and R2 disposition:**
- F1 — **FIXED 2026-04-27.** Docstring drift on `[:mod m t]`: classify.clj
  no longer claims `mod` is supported; replaced with an explicit note
  that the bridge does not translate `mod` even though cp accepts it.
- F3 — **DOCUMENTED + PROBED.** `predicate_reads` silent-default-to-`[]`
  is intentional bridge behavior (rejection is the harness's job; `[]`
  is a legitimate observation). `cp-mops-for-tx` docstring documents
  this. `probe4.clj` adds two probes (`f3a`, `f3b`) verifying the
  silent default produces verdicts indistinguishable from explicit-`[]`.
- F4 — **PUNTED.** Long-history `:multiple-writes-of-same-value`
  exception not yet caught by the bridge. Out of scope for R2 (only
  fires on histories the project doesn't emit).
- F5 — **DOCUMENTED + PROBED.** Bridge passes double-INSERT same-key
  through faithfully; cp silently accepts. `cp-mops-for-tx` docstring
  records the chosen disposition (harness/skeleton is the correct
  validation layer). `probe4.clj` adds `f5a` (same-tx) and `f5b`
  (cross-tx) probes; both match hand-coded baselines.
**R2 audit re-run:** 12/12 boundary cases still match; 4/4 R2 probes
match. JAR rebuilt post-docstring change.

## New hypotheses (2026-05-02 strategic pivot)

Connection: per Aphyr's bugbash 2026 "Paranormal Forms" brief, predicate-
bearing histories don't determine a single DSG — they determine a *family*
of DSGs parameterized by invisible-version assignments. Elle handles a
closed-world subset by enumeration; the open case is wide open. E13's
existing SMT encoding is, accidentally, a symbolic family representation.
The pivot is to expose the family as the system's primary output, not its
inhabitedness.

### H11 — For predicate-bearing histories, the relevant object is the family-of-DSGs implied by candidate invisible-version assignments, not a single DSG
**Status:** PARTIALLY SUPPORTED, claim 4 OVERTURNED (2026-05-02, Team A round 1).
**Evidence:** `H11_FAMILY_DEMO.md` builds a 3-tx history where two distinct
invisible-version assignments yield DSGs with different cycle structure
(one cyclic at SER, one acyclic). E13's encoding admits both as members
of the same family. A-forced and B-anchored variants are externally
distinguishable from the ambiguous case.
**Red-team verdict:** WEAKENS_CLAIM (`RED_TEAM_H11_FAMILY.md`).
- Claim 1 (DSGs structurally distinct) survives.
- Claim 2 (E13 admits both) survives — but the family is *3* members
  not 2; experimenter missed the `T2 < T0 < T1` schedule.
- Claim 3 (A-forced and B-anchored externally distinguishable) survives.
- **Claim 4 (operational utility over cp) OVERTURNED.** Re-encoding the
  demo with `('eq', 'v', 50)` instead of `('lt', 'v', 100)` shows cp
  matches E13 on all three demo cases. The H11 demo is operationally a
  *predicate-translator gap* demo, not a *family-power* demo. With
  cp-translatable predicates, cp does everything E13 does.
- **Reversal: cp is STRICTER than E13 on a 4-tx wrinkle variant.**
  Constructed case where E13 says strict-ser PASS via a
  `T2 < T0 < T1 < T3` model (DELETE-before-INSERT) but cp REJECTS at
  SER with `G-single-item`. E13's family is over-permissive, admits
  physically-implausible serial orders cp correctly excludes.
**Restatement:** H11 is a *predicate-coverage* advance over cp (handles
`lt`/`range`/etc.), not a *family-power* advance.
**Spawned new finding:** see H17 below.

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
**Status:** PARTIALLY SUPPORTED; round-1 soundness bug FIXED (2026-04-27, Team C round 2).
**Round-2 update:** A1 (forced_value soundness), A2 (dead `initial_zero`),
and A3 (silent open-K degradation) are addressed in
`src/jepsen_smt/vset.py`. `forced_value` now does an unbounded SAT
probe by default (returns `None` on the round-1 witness `in_set v
{500, 5000}`). `Snapshot.initial_zero` is plumbed through `narrow` and
`universal_emptiness_check`. `narrow(complete=True)` with
`key_universe=None` raises `ValueError`. `scripts/h15_vset_property.py`
adds (a) round-1 regression checks for A1/A2/A3 and (b) a
cross-validation property test on the boundary corpus: 28 in-scope
cases agree on the row-validity sub-property; 0 divergences. Cases
where E13 says `(none)` for cross-tx reasons (writer-enum, real-time)
remain out-of-scope per A5's framing-gap finding — the property test
is honestly scoped to the row-validity sub-property both classifiers
must agree on. A4/A6/A8 (open-K ForAll, recursion, mod predicate) are
explicitly out of scope this round.
**Round-1 status (preserved for context):** PARTIALLY SUPPORTED with concrete soundness bug.
**Evidence:** `src/jepsen_smt/vset.py` implements predicate algebra with
`intersect`, `union`, `complement`, `project`, `narrow`,
`universal_emptiness_check`. `H15_VSET_DEMO.md` shows six demos:
finite-universe intersection composes 5 predicates in 0.011ms; open-V
narrowing returns forced values; symbolic emptiness check decides
`(gt v 100) ∧ (lt v 50)` UNSAT in 0.65ms with no enumeration.
**Red-team verdict:** PARTIALLY_SUPPORTED with 7 substantive issues
(`RED_TEAM_H15_VSET.md`):
- **A1 SOUNDNESS BUG**: `forced_value` silently truncates the alt-search
  by `search_lo`/`search_hi`; if any alt lies outside the window the
  function lies and returns a wrong forced value.
- **A2 dead code**: `Snapshot.initial_zero` flag has no observable
  effect — `narrow` and `universal_emptiness_check` never call
  `initial_constraint_for`.
- **A3 silent degradation**: `complete=True` over `key_universe=None`
  is a `pass`-branch — caller asks complete, gets partial, no warning.
- **A5 framing gap**: VSet narrows a fixed snapshot; `check_si` searches
  over snapshot assignments. They answer different questions.
- **A6**: `RecursionError` at N=1000 chained intersects; "O(1) at AST
  level" is true per-call, misleading for long chains.
- **A8**: Aphyr's `v % 2 = 0` example requires enumeration — vocabulary
  has no `mod` predicate; the only encoding is large `in_set`.
- **A9**: `universal_emptiness_check` with `key_universe=None` answers
  "predicate satisfiable" not "VSet empty in snapshot."
**What survived:** De Morgan / double-negation / intersect-then-narrow
all agree. Demo 4 (predicate-induced absence pinning a third value
from open-V) is genuine reasoning closed-predicate cannot do.
**Restatement:** A predicate-algebra interface over the SMT encoding
gives strictly more expressive composition than Elle's predicate
language, at no encoding-cost overhead. The underlying solving is
still Z3, equivalent to E13's existing encoder.

### H17 — E13's serial-order encoding admits DELETE-before-INSERT permutations cross-tx, a soundness gap relative to PG row-state semantics
**Status:** OPEN — surfaced by Team A R1 on 2026-05-02 as a side-finding
of the H11 demo.
**Evidence (`RED_TEAM_H11_FAMILY.md`):** in a 4-tx wrinkle variant of
the H11 demo, E13 returns strict-ser PASS via a serial-order model
where T2 (deleter of key K) precedes T1 (inserter of key K). cp
correctly REJECTS at SER with `G-single-item`. No global constraint in
`check_si`/`check_ser`/`check_strict_ser` forces `pos[inserter] <
pos[deleter]` for the same key. The round-5/6 PG-UPDATE-no-op fix
addressed *intra-tx* and *cross-tx W-D-W effect chains*, but not
*cross-tx INSERT/DELETE ordering*.
**Test:** add the constraint `pos[inserter] < pos[deleter]` for every
matched (inserter, deleter) pair on the same key. Re-run boundary corpus
and lattice property test. Confirm regression case (the wrinkle variant
from R1) flips to UNSAT at SER and strict-SER.
**Severity:** soundness gap against PG. Practical impact analogous to
the round-5/6 W-D-W class — surfaceable from synthetic observations and
potentially from the schedule-driven harness if a skeleton has both an
INSERT and a DELETE of the same key in different txs.

### H16 — Model counting (#SMT) over the SMT formula yields a practical isolation-uncertainty measure
**Status:** PARTIALLY SUPPORTED, projection-choice rhetoric WEAKENED, ApproxMC bridge OVERTURNED (2026-05-02, Team B round 1).
**Evidence:** `src/jepsen_smt/counting.py` rebuilds SI/SER/strict-SER
constraints + counts via blocking-clause enumeration. Six boundary cases
in `H16_COUNTING_DEMO.md`. Two cases distinguish what L-legality flattens:
S2-shape DELETE (SI=3/6 vs SER=1/6) and INSERT-DELETE-INSERT-NULL
(SI=24/24 vs SER=12/24).
**Red-team verdict:** WEAKENS+OVERTURNS (`RED_TEAM_H16_COUNTING.md`):
- **Mechanical correctness SUPPORTS**: independent brute-force
  enumeration agrees with E13's blocking-clause SER count on all six.
- **Projection choice WEAKENS claim 4**: swapping SI's projection from
  rank-of-commit to joint event-rank changes headline numbers
  dramatically (24→73 on IDIN, 3→9 on S2-shape, 2→6 on read-only).
  Same denominator N! only fits the rank projection. The "design call"
  framing was rhetoric for a load-bearing choice.
- **ApproxMC bridge OVERTURNED**: false-positive on UNSAT
  (`membership-phantom (eq)`: returns `count=1, consistent=True` where
  blocking-clause says 0). Off by 120× on an N=5 free-permutation case;
  off ~14× on IDIN SI. Should be removed from headline output.
- **SI=24/24 reflects real structure**: stress-tested with N=4 read-from
  chains; SI counter correctly returns 1/24 for chains forcing unique
  commit-order. The 24/24 means snapshot-times are genuinely unconstrained.
**Restatement:** "Mechanical SER permutation-counting under the
rank-of-commit projection works and distinguishes information that
binary L-legality flattens. Calling it an 'isolation uncertainty
measure' is overpromising; it's an observation-ambiguity-under-
projection count."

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

### Round 1 outcome (2026-05-02)

All four E1 + R1 cycles complete; outputs merged onto main; status of
each hypothesis updated above. Net effect: every team's claim survived
in some form, three of four were materially weakened or partially
overturned, and one new soundness gap (H17) surfaced.

Per-team Round 2 disposition:
- **Team A** — ablation: land H17 fix (DELETE-before-INSERT cross-tx
  ordering constraint) + boundary case + restate H11 as predicate-
  coverage advance.
- **Team B** — ablation: drop ApproxMC bridge from `counting.py`,
  document projection choice explicitly, add property test that SER
  count agrees with brute-force on a small corpus, find one
  operationally-meaningful question whose answer materially depends
  on the count.
- **Team C** — ablation: fix `forced_value` soundness bug (A1), remove
  dead `Snapshot.initial_zero` (A2), make `complete=True` over
  `key_universe=None` raise rather than degrade silently (A3); add
  cross-validation property test against `check_si`. Defer "true open-K
  narrowing via ForAll" and "full Aphyr `mod` predicate" as out-of-scope
  for this team's near-term arc.
- **Team D** — ablation: fix docstring drift on `[:mod m t]` (F1), add
  audit cases for F3/F5 robustness probes, optionally add a small
  fuzzer-driven differential against the bridge.
  **R2 outcome (2026-04-27):** F1 docstring fixed; F3 and F5 documented
  + probed (`probe4.clj`, 4 probes, 4/4 match); F4 punted; original
  12-case audit re-run passes 12/12. Optional fuzzer skipped — F3/F5
  probes already exercise the silent-acceptance paths.
