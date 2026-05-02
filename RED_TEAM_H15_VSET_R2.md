# Red-team review of H15 VSet algebra — Round 2

Reviewer: hostile context-free.
Target commit: `3459d5b` (round-2 fix vs. round-1 baseline `ebcafac`).
Worktree: `/Users/jess/src/jepsen-experiemnt/.claude/worktrees/agent-a2fadaea03aefbfb0`.

## Methodology

1. Reproduced both `python scripts/h15_vset_demo.py` (six demos pass)
   and `python scripts/h15_vset_property.py` (3 regression tests PASS,
   28 in-scope corpus cases PASS, 0 divergences). Numbers match the
   experimenter's claims.
2. Backed up `src/jepsen_smt/vset.py` (md5 `cac5927f…`) before any
   experiments; verified end-of-session md5 matches — `vset.py` on
   disk untouched. All mutations done in-process via attribute
   monkey-patching.
3. Hand-built ~25 adversarial probes targeting the post-fix claims
   (unbounded probe correctness, bounded refinement safety, A2
   plumbing edge cases, A3 bypass paths, detection-power on the
   property test, long-chain stress).
4. All scratch test code lives in `/tmp/red_team_h15_r2_*.py`.

## Mutations attempted (detection-power on the property test)

For each of A1, A2, A3 I monkey-patched the corresponding
`vset.py` symbol with a pre-fix-buggy implementation and reran
`scripts/h15_vset_property.py`. The property test exits with
non-zero rc iff the regression check fires.

| Mutation                                           | Property test rc | Regression that fires |
| -------------------------------------------------- | :--------------: | --------------------- |
| `Narrowing.forced_value` ← bounded ±1000 only       | 1 (caught)       | A1 FAIL: unbounded returned 500, want None |
| `Snapshot.initial_constraint_for` ← `BoolVal(True)` | 1 (caught)       | A2 FAIL: initial_zero=True empty=False, want True |
| `VSet.narrow` ← silent open-K fallthrough           | 1 (caught)       | A3 FAIL: complete=True open-K did not raise |

**Verdict: the property test has detection power for all three R1
findings.** Each mutation that should be caught is caught.

## Adversarial probes — Round-2 specific

### B1 — Unbounded probe correctness across vocabulary

Constructed 7 predicates (round-1 witness, single huge in_set value,
range-meet-at-one-point, complement-inside-range, open-right `gt`,
single equality, complement of single value) and asked
`forced_value`. All 7 returned the algebraically correct answer,
including `2**40` and `10**18` for single-value `in_set` (Z3 finds
these without bound). The original round-1 soundness witness
(`in_set v {500, 5000}`) returns None as required.

**Verdict: SUPPORTS A1 FIX.** The unbounded SAT probe over the
in-vocabulary predicate set genuinely answers "alternative exists"
versus "no alternative anywhere", with no observed magnitude
sensitivity.

### B2 — Bounded refinement is conservative (cannot return wrong forced value)

Constructed cases where a small bounded window excludes alternatives
that exist outside it:

- `in_set v {500, 5000}` with `bnd=±100` → unbounded says alt exists → returns None.
- `in_set v {500, 5000}` with `bnd=±1000` → unbounded says alt exists → returns None.
- `eq v 1000` with `bnd=[0, 100]` (excludes the model-picked value) →
  unbounded says no alt → returns 1000 (correctly forced).
- Empty bnd window `[100, 50]` over `eq v 5` → unbounded UNSAT, bounded
  vacuously UNSAT → returns 5 (correct).

The "guard against logic errors" branch (`if bounded SAT: return None`
after unbounded UNSAT) is *logically dead*: bounded UNSAT ⊆ unbounded
UNSAT, so the bounded probe cannot be SAT when its unbounded
super-set is UNSAT. The guard is defensive code that never fires;
**harmless but dead**.

**Verdict: SUPPORTS A1 FIX.** No constructed case returns a wrong
forced value. The bounded-form retention is genuinely a passive
no-op when the unbounded probe is the gating check. The previous
round-1 soundness exploit is closed.

### B3 — A2 plumbing edge cases

| Case                                                           | Got      | Want     | OK |
| -------------------------------------------------------------- | -------- | -------- | -- |
| `(eq v 0)` over `initial_zero=True`, K={0,1,2}                  | empty=False | False | OK |
| `(eq v 0)` over `initial_zero=False`, K={0,1,2}                 | empty=False | False | OK |
| `(gt v 0)` over `initial_zero=True`, K=None                     | empty=False | False | OK (flag inert when K=None — documented) |
| `(gt v 0)` over `initial_zero=True`, K={0,1}                    | empty=True  | True  | OK |
| `(gt v 0)` over `initial_zero=True`, forced={0:5}, K={0,1}      | empty=False | False | OK (forced overrides; k=1 still 0; but forced 0=5 satisfies gt 0) |
| `(eq v 0)` over `initial_zero=True`, forced={0:1}, K={0,1}      | empty=False | False | OK (k=1 with v=0 satisfies) |
| `narrow gt v 0`, init_zero=True, K={0,1,2}, obs=[(0,5)]         | inconsistent | False | OK (init_zero pins value(0)=0; obs forces 5) |

Forced bindings correctly override `initial_constraint_for` (it
returns `BoolVal(True)` for forced keys). The K=None case correctly
makes the flag inert (no keys to attach to). `(eq v 0)` is correctly
SAT under `initial_zero=True` because v=0 is exactly what the flag
permits.

**Verdict: SUPPORTS A2 FIX.** Plumbing is correct. The flag's
observable effect is consistent across `narrow` and
`universal_emptiness_check`.

### B4 — A3 bypass attempts

| Path                                                                  | Behavior |
| --------------------------------------------------------------------- | -------- |
| `narrow(complete=True)` with K=None                                    | raises ValueError as required |
| `narrow(complete=False)` with K=None                                   | works; `Narrowing.complete=False` |
| `project([0,1,2]).narrow(complete=True)`                                | works (project recovers finite K) |
| `K=()` (empty tuple, NOT None) with `complete=True`, obs=[]            | consistent=True (vacuous) |
| `K=()` with `complete=True`, obs=[(0,7)]                                | consistent=True — *does not raise* |

The last row is a minor concern: `key_universe=()` is "finite empty
universe", not None, so the A3 guard does not fire. The narrow
silently asserts a row at key 0 even though 0 is not in the universe.
This is an inconsistency between "key_universe restricts the keys
considered" and "observed_rows can introduce keys outside the
universe". Round-1 didn't flag this, and it's not a soundness
regression — but it's a minor surface area where caller assumptions
could mismatch implementation. The A3 guard handles `K=None` only.

**Verdict: SUPPORTS A3 FIX with a minor caveat.** The complete=True
guard is correctly placed for the documented R1 case. There is no
"silent partial narrowing" bypass via complete=False (Narrowing.complete
is False as advertised; admits(unobserved_key) returns True as
expected for presence-only). The K=() corner is a separate
expressivity question, not a soundness gap.

### B5 — Long-chain RecursionError baseline preserved

| N    | Built? | Z3 emptiness time |
| ---- | :----: | ----------------- |
| 500  | yes    | 18 ms             |
| 800  | yes    | 26 ms             |
| 900  | yes    | 29 ms             |
| 950  | yes    | 30 ms             |
| 999  | RecursionError | n/a       |
| 1000 | RecursionError | n/a       |

Round-1 reported RecursionError at N=1000. Round-2 has not made this
worse (or better). A6 was explicitly out of round-2 scope.

**Verdict: NEUTRAL — round-1 limit preserved, no regression.**

### B6 — Out-of-scope spot check

Verified by direct corpus inspection that exactly 19 of 47 cases
have `observation.predicate_reads = {}` (no predicate reads). Listed
the 19 explicitly: cases #15, #17, #18, #20, #21, #22, #23, #24, #28,
#29, #32, #33, #34, #35, #36, #37, #40, #41, #43. These are point-read
or DELETE/INSERT-only histories where the row-validity sub-property
is structurally inapplicable (vacuously true).

The 4 in-scope cases where E13 says `(none)` and VSet says `VALID`
(#42, #44, #45, #46) and one more where E13 says `ser` and VSet says
`VALID` (#47):

- #42: pred=`(all)`, row=(0, 0) — row matches `(all)` trivially. E13 rejects because no T1 v=0 inserter for key 0.
- #44: rows=[]; vacuously matches. E13 rejects because RYOW: own-INSERT not seen.
- #45: pred=`eq v 12345`, row=(99, 12345) — row matches. E13 rejects because key 99 OOR.
- #46: rows=[]; vacuously matches. E13 rejects because RYOW: own-INSERT(99,5) missing.
- #47: rows=[]; vacuously matches. E13 says `ser` (real-time admits).

For all five, the row-validity sub-property is genuinely independent
of E13's verdict — VSet correctly says "no row violates the
predicate"; E13's `(none)` (or weaker) verdict comes from cross-tx
writer-enum / RYOW / OOR / real-time logic that the row-validity
sub-property does not model. **The classification is honest.**

The strong cross-check ("when VSet says INVAL, E13 must say (none)")
is satisfied: only cases #38 and #39 are VSet-INVAL, and E13 says
`(none)` for both.

### B7 — Property-test latent bug: duplicate-key rows

`row_validity_via_vset` builds `forced = {k: v for (k, v) in rows}`.
If `rows` contains duplicate keys with different values, `forced`
silently keeps the last (k, v) pair. This is benign on the current
corpus (no pred-read result-set has duplicate keys — verified by
linear scan), but if the corpus ever grows to include such a row,
`row_validity_via_vset` and `row_validity_via_python` will diverge.
Concretely:

```
pred = (all,)
rows = [(0, 5), (0, 7)]
py_eval ground truth = True   (every row satisfies (all))
vset                 = False  (forced collapses to {0: 7}; narrow asserts value(0)==5 against value_at(0)=IntVal(7); UNSAT)
```

This is a property-test-level bug, not a vset.py bug. It does not
affect the current 28-of-28 PASS count, because no corpus case has
duplicate-key result-sets. Worth flagging as a follow-up — the
property test could trip silently on a corpus expansion.

**Verdict: WEAKENS the property test's robustness on future corpus
expansion. Does not weaken any current claim.**

### B8 — HYPOTHESES.md mis-labeling of out-of-scope items

The R2 update to `HYPOTHESES.md` says:

> A4/A6/A8 (open-K ForAll, recursion, mod predicate) are explicitly
> out of scope this round.

Cross-referencing R1's labels:

- A4 = `cross_snapshot_intersect` referenced-but-not-implemented (cosmetic).
- A6 = recursion/long-chain (correct).
- A8 = `mod`/`like` predicate vocabulary (correct).
- A9 = `universal_emptiness_check(K=None)` answers a weaker question (open-K, ForAll-style fix suggested).

The parenthetical in HYPOTHESES.md says "open-K ForAll" but matches
this to A4. **A4 is the cross_snapshot_intersect cosmetic; A9 is the
open-K ForAll concern.** This is a labeling mistake.

Additionally, **A5 (parallel-solver framing gap) is not named in the
out-of-scope list** but is also still unaddressed. The property test's
docstring acknowledges A5 inline and scopes itself to a sub-property
both checkers must agree on; this is honest. But the HYPOTHESES.md
out-of-scope list misses A5, and mis-labels A4 vs A9. Cosmetic-honest
flaw — the *content* of which fixes shipped is accurate (A1/A2/A3),
and the property test's scope is honestly stated; only the
out-of-scope cross-reference is loose.

**Verdict: WEAKENS — HYPOTHESES.md accurately describes what was
fixed but mis-references the still-unaddressed items.**

### B9 — `cross_snapshot_intersect` error-message reference

R1 A4 noted the `intersect()` error message advertises a method
called `cross_snapshot_intersect` that doesn't exist. Round-2 did
NOT fix this — the string is still in `vset.py:238`. A4 was
genuinely out-of-scope this round, so this is not a regression, but
the error message remains misleading.

**Verdict: SUPPORTS round-2 scope (A4 was out of scope) but the bug
is unfixed.**

### B10 — Cross-validation against `inference.classify`

The property test runs every case through both classifiers. Direct
inspection of cases #38 and #39 confirms:

- #38: pred=`eq v 100`, row=(0, 0) — `py_eval` False (row violates
  predicate). VSet `is_consistent=False`. E13 returns `(none)`.
- #39: pred=`eq v 100`, row=(0, 50) — `py_eval` False. VSet
  `is_consistent=False`. E13 returns `(none)`.

The agreement direction (`VSet INVAL ⇒ E13 (none)`) holds. Reverse
direction (`E13 (none) ⇒ VSet INVAL`) does not hold and is not
claimed (4 out of 47 cases are `E13 (none) ∧ VSet VALID`, all
explicable by writer-enum / RYOW / OOR / real-time reasons VSet
does not model).

**Verdict: SUPPORTS the property test's row-validity sub-property
agreement claim.**

### B11 — Adversarial unbounded probe under nested negation and k-predicates

| Case                                | Result                | Expected | OK |
| ----------------------------------- | --------------------- | -------- | -- |
| `forced={0: 7}`, narrow obs=[], pred=(all), complete=True | inconsistent (forced_value None) | None | OK (narrow is contradictory: pred=(all) ⇒ absence(0) = ¬True = UNSAT) |
| `¬¬(eq v 5)` forced_value             | 5                     | 5        | OK |
| `(eq k 0) ∧ (eq v 42)` forced_value  | 42                    | 42       | OK |
| solver pre-loaded with `v == 7` and pred=`eq v 5` | None      | None     | OK (UNSAT precheck) |

**Verdict: SUPPORTS A1 FIX across non-trivial AST shapes.**

## Bottom line

H15 round-2 fixes for A1/A2/A3 **survive hostile review**. The
unbounded SAT probe is sound across the in-vocabulary predicate set;
the bounded-refinement retention is logically dead but harmless;
`Snapshot.initial_zero` is plumbed correctly through `narrow` and
`universal_emptiness_check` with sensible behavior under both forced
bindings and K=None; the open-K complete=True path raises the
documented `ValueError`. The property test has detection power for
all three R1 findings (each mutation rerun caught the bug).

**The 28 in-scope / 19 out-of-scope split is honest.** The 19 OOS
cases genuinely have no predicate-reads. The 4 cases where E13 says
`(none)` but VSet says `VALID` (#42/#44/#45/#46) are honestly out of
the row-validity sub-property's scope (writer-enum / RYOW / OOR
reasons E13 catches that VSet doesn't model). The strong cross-check
direction (VSet INVAL ⇒ E13 `(none)`) holds for #38/#39, the only
two genuinely INVAL rows in the corpus.

**Round-2 did not regress** any round-1 finding (long-chain
RecursionError still at N=1000; same as round-1).

Findings that weaken the round-2 narrative but do *not* invalidate
the A1/A2/A3 claims:

1. **HYPOTHESES.md mis-labels its own out-of-scope list.** The
   parenthetical "(open-K ForAll, recursion, mod predicate)" matches
   labels A4/A6/A8 but A4 is the cross_snapshot_intersect cosmetic;
   the open-K ForAll item is A9. Also A5 (parallel-solver framing
   gap) is not named in the out-of-scope list but is also still
   unaddressed. The R2 fix description is accurate; the
   cross-reference to leftover R1 items is loose.

2. **Property test has a latent duplicate-key bug.**
   `row_validity_via_vset` builds `forced = {k: v}` from `rows`,
   silently collapsing on duplicate keys. The current corpus has
   none, but a future corpus expansion that adds a duplicate-key
   result-set would surface a divergence between
   `row_validity_via_python` and `row_validity_via_vset`. Not a
   round-2 claim regression.

3. **Bounded-refinement guard is dead code.** The `if bounded SAT
   return None` guard following an UNSAT unbounded probe is logically
   unreachable. It's harmless but should either be removed or
   commented as deliberately defensive.

4. **`cross_snapshot_intersect` reference still present** (R1 A4).
   Round-2 was not scoped to fix this; HYPOTHESES.md correctly omits
   it from the fix list.

5. **K=() corner-case bypass.** `narrow(complete=True, K=())` admits
   observed rows whose keys are not in the universe, without an
   error. The A3 guard handles `K=None` only, not "empty finite K".
   Not a soundness regression for the documented R1 case.

## Verdict on the experimenter's claim

> H15 is "defensibly supported within its restated round-1 scope"
> after round-2 fixes for the soundness bug, dead code, and
> silent-degradation issues.

**SURVIVES.** The three R1 findings are addressed. The property test
exercises real logic and has detection power. The 28-in-scope claim
is honest. The HYPOTHESES.md mislabeling and the property-test
duplicate-key bug are minor presentation/robustness issues that do
not contradict the round-2 fix claims.

The framing-gap (A5), recursion (A6), vocabulary (A8), open-K
emptiness (A9), and cosmetic (A4) findings remain unaddressed —
honestly named (modulo the labeling mistake) as out-of-scope. H15
"PARTIALLY SUPPORTED" remains the correct overall status; round-2's
scope is the *soundness* / *dead-code* / *silent-degradation* slice,
which is now genuinely closed.

— end —
