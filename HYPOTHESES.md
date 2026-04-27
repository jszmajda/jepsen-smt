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
**Status:** SUPPORTED (with precisely characterized boundary)
**Evidence:**
- 12/12 textbook-correct on the boundary corpus (`scripts/e13_boundary_map.py`)
- Fair head-to-head with Elle's `closed-predicate`: agreement on 7/8
  supported cases; one principled disagreement (intra-tx value-phantom
  under `:true`, where E13 correctly applies PL-2L semantics that
  closed-predicate's membership-only definition misses)
- 4/12 boundary cases lie outside Elle's predicate language entirely
  (neq, gt, lt, range, in_set) — only E13 gives a verdict
**Caveats:** Boundary corpus is team-designed; statistical-scale
evidence on independent corpora is the next step.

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
