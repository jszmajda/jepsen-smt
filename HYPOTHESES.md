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
(`docs/reviews/CRITIQUE_E13.md`, `docs/reviews/REPORT_E13.md`) clarified that what we built is a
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
**Evidence:** `docs/red-team/RED_TEAM_E13_CORPUS.md`, `docs/red-team/RED_TEAM_PREDICATE_A.md`

### H2 — E13's SMT encoding is complete (no false-negative verdicts that miss real anomalies)
**Status:** PROVISIONAL — three RYOW false negatives caught and fixed.
SQL injection bug separately caught (not a soundness issue but a real
safety bug). Phantom-detector tuple-equality bug caught and fixed.
**Caveats:** Completeness is hard to verify without a known-anomaly
corpus larger than 12 cases.

### H3 — E13 covers strictly more cases than Elle's standard rw-register on predicate workloads
**Status:** SUPPORTED.
**Evidence:** rw-register has zero predicate support (verified by
exhaustive grep: `docs/red-team/RED_TEAM_PREDICATE_C.md`). On every predicate-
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
rw-register and closed-predicate (`docs/demos/H10_BRIDGE_AUDIT.md`); 12/12 anomaly-
type sets match; 12+4 adversarial probes match. Time-reversal probe
confirms the post-2026-04-26 realtime-passing fix is intact.
**Red-team verdict:** SUPPORTS_CLAIM (`docs/red-team/RED_TEAM_H10_BRIDGE.md`). Mutation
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
  documents the passthrough.

**R2 red-team verdict (`docs/red-team/RED_TEAM_H10_BRIDGE_R2.md`):** SUPPORTS the
high-level H10 SUPPORTED but three R2 framing claims do not survive:
- **F1 fix is a snapshot, not a regression guard.** Re-adding `[:mod m t]`
  to the docstring is undetectable by the audit (no doc-lint). Adding a
  silently-mistranslating `mod` arm to `translate-predicate` is
  undetectable too.
- **F3's "harness layer's job" framing is vacuous.** No harness-side
  validation of `predicate_reads` actually exists. R2 built a probe
  showing typoed (`"1_0"` instead of `"1/0"`) and empty values yield
  different verdicts (`:strict-serializable` vs `:serializable` with
  `[:G-single-realtime]`). The silent-default is "indistinguishable from
  explicit `[]`" only when the correct answer IS empty.
- **F4 framing is factually wrong.** Fires on N=2 not "long degenerate."
  Trigger is same-(k,v) collision, not history length. The project
  avoids it by convention (`100 + tid * 100`), not structure.
- F5 framing is honest (with minor stale docstring on probe 156-160).
- Original 12/12 + 4/4 hold byte-identical.

**R3 disposition (Team D, 2026-04-27):**
- **F1 — REGRESSION-GUARDED.**
  `scripts/h10_bridge_audit/lint_translate_predicate.py` cross-checks
  `translate-predicate`'s 'Supported translations:' docstring block
  against its `cond` arms. Reports DOCSTRING_LIE on doc-only mentions
  (catches R2's M1 mutation: re-adding `[:mod m t]` to the docstring)
  and DOC_GAP on code-only arms (catches the dual class).
  Demonstrated: re-adding `['mod', m, t] -> [:mod m t]` to the
  docstring without an arm fires the lint. Lint is byte-clean against
  the unmutated source.
- **F3 — VALIDATED AT HARNESS LAYER.** R2's vacuous "harness's job"
  framing is now non-vacuous:
  `src/jepsen_smt/elle_bridge.py::observation_to_history_json` raises
  `PredicateReadShapeError` when an Observation has any `pr` op
  without a matching `(tid, op_idx)` entry in `predicate_reads`.
  Default is validate=True; an opt-out (`validate=False`) preserves
  pre-R3 silent-default behavior for probes that explicitly exercise
  it. `scripts/h10_bridge_audit/test_predicate_reads_validation.py`
  locks down both paths (6 assertions, all pass).
- **F4 — RESTATED HONESTLY.** Replaced "fires only on long degenerate
  histories" with "fires on any history that commits two writes/inserts
  with the same `(key, value)` pair, regardless of length; N=2 is
  sufficient." Project's current generators avoid the trigger by
  convention (distinct values per tid), not by structure. New probe
  `probe-f4-short-same-kv-collision` in `probe4.clj` empirically
  demonstrates the N=2 trigger and pins cp's exception class
  (`:elle.closed-predicate/multiple-writes-of-same-value`) so a future
  cp upgrade silently changing the throw shape is detectable.
- **F5b stale docstring — CORRECTED.** probe4.clj line 156-160 said
  "should be a constraint violation" but cp doesn't flag it; comment
  now describes what the probe actually verifies (faithful passthrough,
  no anomaly).

**R3 audit re-run:** 12/12 boundary cases still match; 5/5 R3 probes
match (4 R2 carry-overs + new F4 trigger demo). JAR rebuilt post
docstring change (md5 differs from R2 baseline since classify.clj has
an updated namespace docstring; verdicts unchanged).

## New hypotheses (2026-05-02 strategic pivot)

Connection: per Aphyr's bugbash 2026 "Paranormal Forms" brief, predicate-
bearing histories don't determine a single DSG — they determine a *family*
of DSGs parameterized by invisible-version assignments. Elle handles a
closed-world subset by enumeration; the open case is wide open. E13's
existing SMT encoding is, accidentally, a symbolic family representation.
The pivot is to expose the family as the system's primary output, not its
inhabitedness.

### H11 — Predicate-coverage advance: E13 handles open-universe predicates (`lt`, `range`, `neq`, etc.) that cp's translator returns `unsupported` for
**Status:** RESTATED 2026-05-02 (Team A round 2). Original family-power
framing OVERTURNED in round 1 (`docs/red-team/RED_TEAM_H11_FAMILY.md`); the demo
held up only as a predicate-coverage example.
**Evidence:**
- For cp-translatable predicates (e.g. `eq`), cp matches E13 on every
  demo case (ambiguous / A-forced / B-anchored). No family-power gap.
- For cp-untranslatable predicates (`lt`, `range`, `neq`, …), cp returns
  `unsupported`; E13 returns a verdict. This is the H4 result, restated
  under the H11 demo lens.
**What does NOT hold (per round-1 red-team):**
- The "family-of-DSGs is a richer object than cp's per-anomaly inspection"
  claim. With cp-translatable predicates, cp gives identical verdicts.
- The original demo's "two-member family" framing — Z3 enumeration found
  three satisfying serial orders, including a `T2 < T0 < T1`
  DELETE-before-INSERT schedule that cp correctly excludes. Closed in
  round 2 by the H17 fix.
**See also:** H17 (the soundness gap surfaced by this round, now fixed).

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
must agree on. The following R1 findings remain unaddressed and are
explicitly out of scope this round:
- A4 (`cross_snapshot_intersect` referenced-but-not-implemented;
  cosmetic);
- A5 (parallel-solver framing gap; acknowledged inline in the
  property test docstring, which scopes itself to the
  row-validity sub-property both classifiers must agree on);
- A6 (RecursionError at long intersect chains; ~N=1000 limit);
- A8 (mod/like predicate vocabulary missing); and
- A9 (`universal_emptiness_check(K=None)` answers a weaker
  "predicate satisfiable" question instead of the open-K
  ForAll-style "VSet empty in snapshot" question).
**Round-1 status (preserved for context):** PARTIALLY SUPPORTED with concrete soundness bug.
**Evidence:** `src/jepsen_smt/vset.py` implements predicate algebra with
`intersect`, `union`, `complement`, `project`, `narrow`,
`universal_emptiness_check`. `docs/demos/H15_VSET_DEMO.md` shows six demos:
finite-universe intersection composes 5 predicates in 0.011ms; open-V
narrowing returns forced values; symbolic emptiness check decides
`(gt v 100) ∧ (lt v 50)` UNSAT in 0.65ms with no enumeration.
**Red-team verdict:** PARTIALLY_SUPPORTED with 7 substantive issues
(`docs/red-team/RED_TEAM_H15_VSET.md`):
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

**R2 fixes (`worktree-agent-a2fadaea03aefbfb0` commit `3459d5b`):**
- A1 (forced_value soundness): unbounded SAT probe (`s.add(v_expr !=
  v_int); s.check()`). Returns None if alternative exists anywhere across
  the integers; bounded form retained as optional refinement.
- A2 (Snapshot.initial_zero): plumbed through (not removed). `narrow()`
  and `universal_emptiness_check()` call `snapshot.initial_constraint_for`
  per key. Flag is now observable.
- A3 (silent degradation): `narrow(complete=True)` with `key_universe=None`
  raises `ValueError`.
- Cross-validation property test at `scripts/h15_vset_property.py`: 28
  in-scope cases pass, 0 divergences.

**R2 red-team verdict (`docs/red-team/RED_TEAM_H15_VSET_R2.md`):** SUPPORTS the
fixes. Detection-power confirmed via in-process monkey-patches; A1
unbounded probe sound across vocabulary including 2^40 / 10^18 values;
A2 plumbing correct; A3 raises consistently; 28/19 in-scope/out-of-scope
split honest; no regression. Three minor findings:
- HYPOTHESES.md mislabel of out-of-scope items (says "A4/A6/A8" but
  A4 is `cross_snapshot_intersect`-cosmetic; the open-K ForAll concern
  is A9). A5 (parallel-solver framing gap) is unaddressed but
  acknowledged inline in the property test.
- Property test has a latent duplicate-key bug: `forced = {k: v}` from
  rows collapses duplicate-key entries. Concrete witness `pred=(all),
  rows=[(0,5),(0,7)]` would diverge between vset and python, but no
  current corpus case hits this.
- Bounded-refinement guard is dead code (logically dead branch:
  bounded UNSAT ⊆ unbounded UNSAT). Harmless.
- A3 guard catches `key_universe=None` but not `key_universe=()` with
  rows that introduce keys outside the universe.

**R3 disposition (Team C):** correct the HYPOTHESES.md mislabel; close
the latent duplicate-key bug in the property test (canonicalize rows
before `dict(rows)` or use list-of-tuples); decide on the K=() guard
(either treat as None or accept as legitimately-empty universe).

### H18 — `_tx_effective_state` drops pure-WRITE writers on insertable keys, producing false-negatives in all four production checkers
**Status:** OPEN — surfaced by Team B R3 red-team on 2026-05-02 as a side-finding while validating the H16 counting fix's "latent inference.py" claim.

**Evidence (`docs/red-team/RED_TEAM_H16_COUNTING_R3.md`):** `_writers_of_key` /
`_tx_effective_state` in `src/jepsen_smt/inference.py` compute effective
state per-tx-in-isolation. A pure-WRITE on an *insertable* key (a key
some OTHER tx INSERTs) starts from `present=False` for the
isolated-tx view; the WRITE is treated as a no-op (PG-UPDATE-on-absent
semantics, R5/R6 fix); effective state stays `None` and the tx is
never yielded as a writer. But under cross-tx serial ordering, if the
INSERT-er commits BEFORE the pure-WRITE-er, the row IS present at the
WRITE-er's pos and the WRITE produces value v.

**Smallest witness:**
```python
sk = Skeleton([
    Transaction(0, [Op.insert(0, 1)]),
    Transaction(1, [Op.w(0, 2)]),     # pure WRITE on insertable key 0
    Transaction(2, [Op.r(0)]),
], n_keys=1)
obs = Observation(reads={(2, 0): 2}, ...)  # T2 reads 2

# Brute-force: SER=1 (T0 < T1 < T2 is the unique satisfying order).
# All 4 production checkers (check_rc, check_si, check_ser,
# check_strict_ser) return False. classify() returns None.
```

The boundary corpus has 0/48 cases of this shape; the bug was hidden by
selection bias. R3 red-team's brute-force-vs-encoder property test at
N=5 surfaces additional under-counting of the same family.

**Severity:** soundness gap — false-negatives on legitimate observations.
More fundamental than the H17 cross-tx-DELETE class because it affects
all four checkers and triggers on basic INSERT+pure-WRITE+matching-read
patterns that real workloads emit.

**Test:** fix `_tx_effective_state` to take a global view: a pure-WRITE
on an insertable key contributes a (tid, value) entry conditional on
"some committed inserter exists." Encoders then add the constraint
`commit[inserter] < commit[writer]` (or pos[] equivalent) for the WRITE
to be effective. Re-run boundary corpus + brute-force property test.

**Related:** R3 red-team also confirmed Team B's R3-flagged Bug A
(case 24 `check_strict_ser` returns False on WRITE-DELETE-WRITE-NULL
where strict-SER is satisfiable under PG row-state). Bug A may share
root cause with Bug B/H18 — both involve pure-WRITE-on-insertable
semantics.

### H17 — E13's serial-order encoding admits DELETE-before-INSERT permutations cross-tx, a soundness gap relative to PG row-state semantics
**Status:** OPEN — R2 fix attempt OVERTURNED by Team A R2 red-team (2026-05-02). Needs R3 narrowing.

**R2 fix attempt (committed but over-strict):**
**Evidence (`docs/red-team/RED_TEAM_H11_FAMILY.md`):** in a 4-tx wrinkle variant of
the H11 demo, E13 returns strict-ser PASS via a serial-order model
where T2 (deleter of key K) precedes T1 (inserter of key K). cp
correctly REJECTS at SER with `G-single-item`. No global constraint in
`check_si`/`check_ser`/`check_strict_ser` forced `pos[inserter] <
pos[deleter]` for the same key. The round-5/6 PG-UPDATE-no-op fix
addressed *intra-tx* and *cross-tx W-D-W effect chains*, but not
*cross-tx INSERT/DELETE ordering*.
**Fix (`src/jepsen_smt/inference.py:_insert_delete_pairs`):** for every
cross-tx (inserter, deleter) pair on the same key, all three encoders
add `commit[inserter] < commit[deleter]` (SI) or `pos[inserter] <
pos[deleter]` (SER, strict-SER). Intra-tx INSERT-then-DELETE chains
remain handled by `_tx_effective_state` (round 5/6) and are not
re-emitted as constraints.
**Verification:**
- Boundary corpus: 48/48 pass post-fix (case 18 expected updated from
  strict-ser to ser to reflect the fix; new case 48 = the wrinkle
  regression, now correctly classifies as RC-only).
- Lattice property test: 5000 cases × 5 seeds, 0 inversions.
- H11 family demo: all three cases (ambiguous strict-ser, A-forced
  fail-ser, B-anchored strict-ser) preserve their advertised verdicts.
**Cost:** case 18 ("delete-then-insert-cross-tx") drops from strict-ser
to ser. Real-time T0 < T1 conflicts with the new pos[T1] < pos[T0]
constraint, so strict-SER must reorder; SER still admits via T1 < T2 < T0.
The experimenter framed this as "an honest tightening — under PG's
strongest interpretation (SSI with predicate locks)…" but R2 red-team
overturned that framing — see below.

**R2 red-team verdict: OVERTURNS (`docs/red-team/RED_TEAM_H17_FIX_R2.md`):**
- **False positives on real PG histories** verified against PostgreSQL
  17.6 SERIALIZABLE:
  - Probes 4b/7/9 (intra-tx INSERT-DELETE shadowing cross-tx INSERT):
    `T0:INSERT(0,50)+DELETE(0); T1:INSERT(0,60); T2:r(0)=60`. PG executes
    cleanly to strict-SER. cp says strict-SER. **E13 wrongly drops to SER**.
  - Probe 11 (INSERT-DELETE-INSERT lifecycle): `T0:INSERT(5,100);
    T1:DELETE(5); T2:INSERT(5,200); T3:r(5)=200`. PG runs cleanly to
    strict-SER. cp says strict-SER. **E13 wrongly drops to SER**.
- **Case 18's verdict change is data-fitting**, not soundness improvement.
  cp returns strict-serializable for case 18, not SER. Real PG also runs
  case 18 sequentially with no anomaly (strict-SER). The 48/48 pass was
  achieved by walking case 18's expected verdict down to match the
  over-strict E13 output.
- **0 lattice inversions is not evidence of soundness.** Uniform
  over-strictness preserves monotonicity, so the lattice property test
  cannot detect this bug class.
- **Root cause:** `_insert_delete_pairs` enumerates the full Cartesian
  product `inserters(k) × deleters(k)` and asserts `pos[i] < pos[j]` for
  *every* pair. This conflates (a) distinct row-instance lifecycles
  (insert→delete→re-insert) with (b) genuine cross-tx pairs of the same
  row instance.

**Recommendation for R3 (Team A):** narrow the constraint to per-op-pair
with row-instance tracking, matching cp's positional model. As an
interim step, filter pairs where the candidate "deleter" tx's
DELETE_SENTINEL effective state arose from an intra-tx INSERT-then-DELETE
collapse — that single change eliminates Probe 4b's false positive but
not Probe 11's. Probe 11 requires distinguishing the row instance
inserted by T0 from the row instance inserted by T2, which the current
encoder doesn't model. Case 18's expected verdict should be reverted to
strict-ser to match cp and PG.

### H16 — Model counting (#SMT) over the SMT formula yields a practical isolation-uncertainty measure
**Status:** PARTIALLY SUPPORTED, projection-choice rhetoric WEAKENED, ApproxMC bridge OVERTURNED (2026-05-02, Team B round 1).
**Evidence:** `src/jepsen_smt/counting.py` rebuilds SI/SER/strict-SER
constraints + counts via blocking-clause enumeration. Six boundary cases
in `docs/demos/H16_COUNTING_DEMO.md`. Two cases distinguish what L-legality flattens:
S2-shape DELETE (SI=3/6 vs SER=1/6) and INSERT-DELETE-INSERT-NULL
(SI=24/24 vs SER=12/24).
**Red-team verdict:** WEAKENS+OVERTURNS (`docs/red-team/RED_TEAM_H16_COUNTING.md`):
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

**R2 fixes (`worktree-agent-a08011ae3b60a0fc6` commit `e2bdd52`):**
- ApproxMC bridge removed (`-127` LOC). Verified by `grep -rn
  "approxmc\|pyapproxmc" --include="*.py"` → 0 hits.
- Projection-choice paragraph added to `counting.py` module docstring
  and `docs/demos/H16_COUNTING_DEMO.md`.
- Property test at `scripts/h16_counting_property.py`: brute-force
  enumerate N! permutations for 6 cases (N≤4); reports `PASS (12
  assertions on 6 cases)`.
- Forensic operationally-meaningful question identified (SER=1 vs
  SI=3 explains how much weaker than promised an SER-illegal SI-legal
  observation actually is).

**R2 red-team verdict (`docs/red-team/RED_TEAM_H16_COUNTING_R2.md`): WEAKENS+OVERTURNS
the cleanup's "defensibly SUPPORTED" framing.**
- ApproxMC genuinely gone — SUPPORTS.
- Property test catches asymmetric bugs (mutations A/B/C); blind to
  correlated bugs across both files (mutation D — same weakening in
  both `counting.py` and the brute-force `_respects_realtime`). Standard
  property-test caveat.
- **CRITICAL: PICK_NAMES is a curated 6 of ~33 boundary cases.** Running
  the property test's brute-force on every small-N case in
  `e13_boundary_map.CASES` produces **4 disagreements**:
  - `aborted predicate reader`: brute=1, counting=2 (counting inflates
    by aborted-tx pos[] freedom — internal inconsistency with `n_total=N!`
    over committed-only).
  - **`WRITE-DELETE-WRITE-NULL`: brute SER=12, counting=6; brute strict=1,
    counting=0. Genuine semantic bug** — counting.py's NULL-read encoding
    excludes non-DELETE writers from `[delete_tx, reader]` window, but
    PG row-state says WRITE-on-absent is no-op so they should be allowed.
  - `delete-removes-from-pred-result`: brute SER=2, counting=4.
  - `S2-shape DELETE pred=neq,v,0 sequential`: brute SER=2, counting=4.
- Doc paragraph's specific number `73` (IDIN event-rank) not
  reproducible: with proper event-rank blocking, get 108 distinct
  sequences. The 6 and 9 numbers reproduce. Qualitative point survives;
  specific 73 is an R1 artifact the doc faithfully but unverifiably
  repeats.

**R3 disposition (Team B):** widen `PICK_NAMES` to all small-N (N≤4)
boundary cases; fix the WRITE-DELETE-WRITE-NULL semantic bug
(counting.py's NULL-read window should allow non-DELETE writers between
the delete and the reader); fix the aborted-tx pos[] inflation (count
only over committed-tx orderings); update the doc with the verifiable
number (108) for IDIN event-rank.

**R3 fixes (worktree-agent-af90877809caef923, this commit):**
- `_insert_effective_set(sk, obs, key, exclude_tid)` helper added in
  `counting.py`. Returns the set of committed txs whose effective
  contribution to `key` brings the row to a *present* state via INSERT.
  Pure-WRITE writers on initially-populated keys are NOT in this set
  (PG row-state: WRITE on absent row is a no-op).
- NULL-read encoding (point + predicate, both SER and SI): the
  "DELETE option" now constrains only INSERT-effective writers from
  the (delete, reader) window. Pure-WRITE writers can sit anywhere.
  Fixes WRITE-DELETE-WRITE-NULL: brute SER=12 strict=1 now matches.
- Matching-value encoding (point + predicate, both SER and SI): when
  the chosen writer W is non-INSERT-effective AND the key is
  initially populated, DELETE other-writers m must be ≥ reader (not
  ≤W or ≥reader). Fixes `delete-removes-from-pred-result` and
  `S2-shape DELETE pred=neq,v,0`: brute SER=2 now matches.
- `pos[]` enumeration projection moved to committed-tids only.
  `n_total = (n_committed)!`. Fixes `aborted predicate reader`
  inflation: count=1 / n_total=1 (was count=2 / n_total=1).
- Property test widened to all 48 boundary cases with N ≤ 4. **96
  assertions on 48 cases, all pass post-fix** (was 12 on 6).
- `docs/demos/H16_COUNTING_DEMO.md` and `counting.py` docstring: 73 → 108 for
  the IDIN event-rank projection number.
- `requirements.txt`: dropped `pyapproxmc==4.1.24` (declared but
  never imported since R2's removal).

**Open finding flagged for next round:** `inference.py`'s
`check_ser` / `check_strict_ser` / `check_si` carry the same
encoding bug. For WRITE-DELETE-WRITE-NULL, `check_strict_ser`
returns False (no model) where the case is actually
strict-serializable under PG row-state. Verdict happens to match
the corpus's `expected: serializable` because the expected was
written under different semantic assumptions; both the encoder and
the expected are wrong in matching ways. Not in scope for this turn
— the R2 directive said the bug was in counting.py and that was the
narrowest correct read of "what counting needs to fix." Propagating
the fix to inference.py would change case 24's expected verdict and
should be a separate hypothesis-management decision.

## Hypotheses retired (overturned or made obsolete)

### Original Hypothesis (pre-fix): "20× speedup of SMT-guided generation over random workloads"
**Final status:** OVERTURNED then RESTATED as 5× over a structurally-
fair-random baseline. The original framing was an artifact of how
weak the original random was. Plus a separate bug surfaced: the SMT
solver wasn't actually steering; the test shape was hand-written.
After rebuilding the generator to put Z3 in the design loop, the 5×
held up. (See E1 catalog entry, `docs/red-team/RED_TEAM_E1.md`.)

### Original Hypothesis: "27/30 anti-dep cycles E13 detects that Elle misses"
**Final status:** WEAKENED to 24/30 with explicit honest framing.
The original 30 was inflated by 7 duplicate skeletons; the dedupe
left 23 distinct. The framing implied a structural Elle limitation
when in fact our bridge was discarding realtime evidence. After
fixing the bridge to pass realtime info to Elle, gap shrank. The
honest claim — "for arbitrary-predicate / open-universe workloads,
E13 is the only oracle" — survives. (See `docs/red-team/RED_TEAM_E13_CORPUS.md`.)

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

### Phase 2 outcome — Team E rounds 1-3 (+ rework per round) (2026-05-02)

Phase 2 guider tier CLOSED. End-to-end demo against real PostgreSQL
REPEATABLE READ converges in one iteration on the headline workload;
adversarial 2-free-position case iterates >1 round, demonstrating
real iterative narrowing.

**Round 1 — GhostFamily API (H12).** E1 + E1' rework. Built
`src/jepsen_smt/ghost_family.py` exposing `extract_ghost_family(obs)`
returning `forced_versions / free_versions / per_level / consistent_with
/ family_size / unresolved_versions`. R1 PARTIAL with five findings
(F1 RYOW labeling, F2 per-level lumping, F3-F5 minor); E1' rework
closed all five. R1' verified detection-power on each fix; surfaced
two new findings (F2' RC under-count, F5' truncated-budget false
forced) carried as known limitations into E2.

**Round 2 — probe ranker (H14a).** E2 + E2' rework. Built
`src/jepsen_smt/experiment_guider.py` with three probe types: point-
pin, predicate-split, unresolved-point-pin. Information-gain scoring
via Shannon entropy reduction. R2 found three E3-blocking issues:
F-A "conservative under-promise" framing was wrong (estimate
overshoots under correlated ghosts), F-B mock-execute didn't match
schedule semantics, F-C `attach_probe_to_skeleton` IndexError. E2'
rework closed all three: added `attach_probe_to_skeleton(obs, probe)`
helper and `attach_probe_observation(obs, probe, results)` companion;
rewrote mock-execute schedule-faithfully; reframed "best-effort
estimate, NOT a lower bound." R2' verified all five and surfaced
I-3 (helper hardcodes after-all-commits timing — exactly what E3
needed to extend).

**Round 3 — end-to-end Aphyr demo (H14).** E3 PARTIAL — plumbing
worked but family didn't narrow under PG-RC; experimenter diagnosed
the encoder treating probe-tx as having independent snapshot. R3
red-team accepted the diagnosis BUT demonstrated empirically that
**the demo CAN narrow** with two changes: switch to PG-RR (RC has
no snapshot constraints to propagate) and use retroactive-prepend
as the merge step (reuses existing `_modify_observation_with_ghost_pin`).
E3' rework implemented both: new schedule (T1 commits before T0,
T0 begins, T2 commits during T0, T0 commits last); merge step calls
`_modify_observation_with_ghost_pin` with the probe's PG-observed
value. R3' verified literally — initial obs strict-SER consistent
with family_size=3, H=1.585 bits, 1 free position; after 1 probe
iteration family_size=1, H=0.000, 0 free, convergence_reason=resolved.
Real PG calls confirmed (2 per loop). Adversarial 2-free-position
case iterates >1 round (12 → 4 → 2 family sizes) — convergence is
not a 1-iteration fluke.

H12 status: **SUPPORTED.** GhostFamily API matches `classify` on
29/29 boundary cases; per-level decomposition exposes information
the existing oracle hides.

H14 status: **SUPPORTED end-to-end against real PostgreSQL.** The
guider's top-1 probe collapses ≥50% of free positions to forced
(1 → 0 in the headline case, 100%); iteration converges in a small
number of rounds (1 for headline, 2 for adversarial 2-free case).
Narrowing comes from a real PG observation, not synthetic simulation.

H14a (probe ranker) status: SUPPORTED with named caveats —
information-gain estimate is best-effort (can overshoot under
correlated ghosts or naive scheduling); the schedule-aligned helper
is currently hand-coded for the demo (not generalized).

**Phase 3 GATE: GREEN.** Proceed to wrap-up.

### Phase 1 outcome — Round 4 (+R5 for Team B) (2026-05-02)

Phase 1 substrate hardening CLOSED. All four teams' fixes survived their
final R-attacks with empirical verification. Boundary corpus 58/58 post-merge.

Per-team Phase 1 final status:
- **Team A — CLOSED.** R4 Option B (added 4th filter `_has_downstream_observation`)
  closes the 2/4 over-strict cases at SER level without breaking case 48.
  R4 red-team SUPPORTS. Lattice 0 inversions on 125,000 cases. Mutation
  tests confirm filter 4 is load-bearing. Residual: cases 52/53 cp says
  strict-ser, encoder says ser — re-framed by red-team as cp under-detection,
  not encoder over-strictness. Backlog.
- **Team B — CLOSED via R5.** R4 fix OVERTURNED on three findings (false
  brute-force claim, RC regression on aborted-inserter, widened RYOW gap).
  R5 addressed all three: propagated H18 precondition to `check_rc`,
  added `_own_preceding_write_conditional` for reader-side RYOW, extended
  `_source_constraint_*` for cross-tx pure-WRITE-on-initially-populated
  with DELETE-eff-no-op. R5 red-team SUPPORTS — verified literally:
  brute-force seeds 1-5 × n=1500 = 7500 cases 0 under-strict; seeds 11-30
  additional 30,000 cases 0 under-strict; N=6 and N=7 stress (4,000) 0
  under-strict. Three new corpus cases (54-58 numbering after merge).
- **Team C — CLOSED at R3.** No R4.
- **Team D — CLOSED with backlog.** R4 closed F1/F4/F3/F4-docstring;
  R4 red-team SUPPORTS. One escalation worth tracking: F1 lint
  `case`/`condp` evasion is concrete-not-academic — `case` already used
  3x in classify.clj; AST-based check needed long-term. Backlog.

Process finding (Team B R5 red-team): the shared venv's editable install
points at one specific worktree, causing false DIFFs in other worktrees
without `PYTHONPATH` override. Reinstalled to point at main post-merge.

H18 status: SUPPORTED + FIXED. The pure-WRITE-on-insertable-keys soundness
gap and the related Bug A (case 24 strict-SER false-negative) are both
closed. The fix composes correctly with R5/R6 PG-UPDATE-no-op and R3 H17
narrowing. Property tests verified literally per seed-set discipline.

**Phase 2 GATE: GREEN.** Proceed to Team E.

### Round 3 outcome (2026-05-02)

All four E3 + R3 cycles complete; outputs merged onto main; boundary corpus
51/51 post-merge. Net effect: R2 findings closed for all four teams, but
Team B's R3 surfaced a more fundamental NEW bug (H18 below) that affects
all four production checkers.

Per-team R3 verdicts:
- **Team A — H17 rework SURVIVES.** Three-part filter
  (`_is_genuine_cross_tx_deleter`, `_is_genuine_cross_tx_inserter`,
  `_ins_before_del_evidence`) closes all four R2 false-positive probes
  (4b/7/9/11). Case 18 reverted to strict-ser without data-fitting (filter
  produces empty pair set). Case 48 (original H17 wrinkle) still RC.
  Boundary 51/51, lattice 0 inversions on 7,500×5, brute-force property
  test 0 under-strict on 600 cases. R3 red-team minor finding: 2/4
  "informational over-strict" cases at SER level are NOT cp-aligned —
  filter 3's real-time evidence over-applies at SER/SI where real-time
  shouldn't constrain. R4 candidate: gate filter 3 only at strict-SER.

- **Team B — R3 fixes SUPPORTED, but spawns new H18.** All 4 R2 counting
  disagreements closed by `_insert_effective_set` helper (PG row-state
  cross-tx). Aborted-tx framing: `n_total = (n_committed)!`. Property
  test widened to 96 assertions × 48 cases, all pass. Doc number 73→108
  (verified by independent brute-force). **R3 red-team confirmed two
  latent soundness findings in `inference.py` itself:**
  - **Bug A** (case 24): `check_strict_ser` returns False on
    WRITE-DELETE-WRITE-NULL where strict-SER is satisfiable under PG
    row-state. Latent false-negative.
  - **Bug B** (NEW, more fundamental): `_writers_of_key` /
    `_tx_effective_state` drop pure-WRITE writers on insertable keys.
    Smallest witness: `T0 INSERT(0,1); T1 WRITE(0,2); T2 r(0)=2`.
    Brute-force says SER=1; ALL FOUR production checkers return False.
    See H18.

- **Team C — R3 cleanup SURVIVES.** All three R2 minor findings
  (HYPOTHESES.md mislabel, dup-key bug in property test, K=() bypass)
  closed. Detection-power confirmed; corrected labels match codebase;
  29 in-scope corpus + 5 regressions all pass. Residual observation:
  `dict(rows)` patterns exist in `inference.py` (4 sites) and
  `counting.py` (2 sites) — out of H15 scope but worth a future
  cross-cutting audit.

- **Team D — R3 fixes MOSTLY SUPPORTED.** F1 lint guard, F3 harness
  validation, F4 honest restatement, F5b docstring all land. Four minor
  R3 weaknesses surfaced:
  1. F1 lint regex-coupled to `(first pred-json)`; an arm using
     `(nth pred-json 0)` bypasses (mutation MD).
  2. F4 probe records exception-class drift in JSON but `lein run` exits
     0 — records but doesn't fail.
  3. F3 default-True validation introduces latent regression risk for
     aborted-before-pr observations (no callers exercise it currently).
  4. F4 docstring narrative is too broad (implies any same-(k,v) writes
     trigger; empirically same-tx and failed-tx don't).

Per-team Round 4 disposition:
- **Team A — small fix (R4 optional).** Move H17 pair constraint to
  strict-SER only (or gate filter 3 on "downstream observed read of the
  row instance"). Closes the 2/4 over-strict cases.
- **Team B — REWORK substantial.** Land H18 fix (`_tx_effective_state`
  must yield pure-WRITE writers on insertable keys when an INSERT
  appears in any committed tx for that key). Verify Bug A also fixed.
  Add the 3-tx INSERT/WRITE/READ witness to boundary corpus. Raise
  property test N_LIMIT to 5.
- **Team C — CLOSED.** No more rounds unless something new surfaces.
- **Team D — small cleanup (R4 optional).** Broaden F1 lint regex; make
  F4 probe exit non-zero on drift; reconcile F3 default-True with
  aborted-tx paths; tighten F4 docstring.

### Round 2 outcome (2026-05-02)

All four E2 + R2 cycles complete; outputs merged onto main. Net effect:
two teams (C, D) survived their R2 attacks with minor findings; two
teams (A, B) had their R2 fixes materially weakened or overturned.

Per-team Round 3 disposition:
- **Team A — REWORK.** H17 fix (Cartesian-product `_insert_delete_pairs`)
  is over-strict; produces false positives on real PG histories. Narrow
  to row-instance lifecycle tracking, matching cp's positional model.
  Revert case 18's expected verdict to strict-ser. Interim filter for
  intra-tx INSERT-DELETE collapses eliminates Probe 4b's false
  positive but not Probe 11's (which requires distinguishing
  row-instance T0 vs row-instance T2). Delete `_insert_delete_pairs`
  helper or replace with row-instance-aware version.
- **Team B — FIX semantic bug + widen.** Fix `counting.py`'s
  WRITE-DELETE-WRITE-NULL NULL-read window to allow non-DELETE writers
  in `[delete_tx, reader]` (PG-UPDATE-no-op semantics). Fix aborted-tx
  pos[] inflation in `counting.py` (count only over committed-tx
  orderings). Widen `PICK_NAMES` in `scripts/h16_counting_property.py`
  to all small-N boundary cases. Update doc with reproducible IDIN
  event-rank number (108, not 73).
- **Team C — minor cleanup.** Correct HYPOTHESES.md A4/A9/A5 mislabels
  in H15. Close latent duplicate-key bug in property test
  (`forced = {k: v}` collapses dups; canonicalize). Decide on
  `key_universe=()` guard.
- **Team D — minor cleanup.** Add docstring-lint regression guard for
  F1; add harness-side validation that every `pr` op has a corresponding
  `predicate_reads` entry (or document explicitly that no validation is
  expected); restate F4's framing from "long degenerate" to
  "same-(k,v) collision."
  **R2 outcome (2026-04-27):** F1 docstring fixed; F3 and F5 documented
  + probed (`probe4.clj`, 4 probes, 4/4 match); F4 punted; original
  12-case audit re-run passes 12/12. Optional fuzzer skipped — F3/F5
  probes already exercise the silent-acceptance paths.
