# Red-team review of H16 counting cleanup (Round 2)

Reviewing `e2bdd52`: drop-ApproxMC + projection-doc + property-test cleanup against R1 baseline `4ca7888`.

## Methodology

1. Reproduced demo (`scripts/h16_counting_demo.py`) and property test
   (`scripts/h16_counting_property.py`). Both pass clean.
2. **Detection-power tests** (mutate counting.py, run property test):
   - Mutation A: drop the SER `s.add(z3.Or(*options))` for value-bearing point-reads.
   - Mutation B: weaken `_build_strict_ser_solver` real-time precedence (`<` → `< x - 1e9`).
3. **Independence test** (mutate brute-force enumerator, run property test):
   - Mutation C: ignore DELETE in the brute enumerator's `_apply_tx_committing`.
4. **Dual-mutation test** (correlated breakage in both):
   - Mutation D: weaken real-time in *both* the property-test enumerator and counting.py.
5. **Coverage stress**: run brute-force vs counting on **every** boundary case
   with N≤5 committed (~33 cases), not just the 6 picks in PICK_NAMES.
6. **Projection-swap reproducibility**: re-derive the doc's `24→73`
   (event-rank IDIN) using the documented projection.
7. **ApproxMC ghost search**: grep for any transitive imports.
8. All mutations reverted; `git status` clean against `e2bdd52`.

## Mutations attempted

### Mutation A: drop SER value-bearing point-read constraint

- **What**: replaced `s.add(z3.Or(*options))` with `pass` at counting.py:219.
- **Hypothesis if property test is real**: at least one case fails.
- **Result**: 1 mismatch — `insert-then-point-read-cross-tx: brute SER=1 but E13 SER=2`.
- **Verdict**: SUPPORTS_CLAIM (property test catches dropped SER constraints).

### Mutation B: weaken strict-SER real-time precedence

- **What**: `if ci < sk_ns` → `if ci < sk_ns - 1_000_000_000` at counting.py:335.
- **Hypothesis if property test is real**: at least one strict-SER case fails.
- **Result**: 2 mismatches:
  - `read-only predicates: brute strict-SER=1 but E13 strict-SER=2`
  - `INSERT-DELETE-INSERT-NULL: brute strict-SER=0 but E13 strict-SER=12`
- **Verdict**: SUPPORTS_CLAIM (property test catches weakened real-time).

### Mutation C: corrupt brute-force enumerator's DELETE handling

- **What**: comment out the DELETE branch in `_apply_tx_committing`.
- **Hypothesis**: if brute-force is *truly independent* of counting.py,
  some cases will mismatch.
- **Result**: 3 mismatches (S2-shape DELETE pred=all SER+strict, IDIN SER).
  Specifically `IDIN SER: brute 8 ≠ E13 12`, `S2-shape: brute 0 ≠ E13 1`.
- **Verdict**: SUPPORTS_CLAIM — enumerator and counting.py have
  independent DELETE logic. The property test's PASS is not by
  shared bug.

### Mutation D: dual mutation (both wrong, same way)

- **What**: weaken real-time in BOTH counting.py (line 335) AND
  the brute-force enumerator's `_respects_realtime` (line 221).
- **Hypothesis if property test is robust**: should fail (would
  expect the brute count to differ from E13 in at least one case
  because the underlying semantics each is "implementing" diverged
  from the spec at the same point but is implemented differently —
  Z3 disjunction vs Python loop).
- **Result**: PASS (12 assertions on 6 cases). Both happen to be
  identical-shape "drop a constraint that wasn't binding for these 6
  cases anyway."
- **Specifically**: under dual-mutation D, IDIN strict-SER goes 0→12
  in BOTH (matches), and read-only predicates 1→2 in BOTH (matches).
- **Verdict**: WEAKENS_CLAIM (property test cannot catch correlated
  bugs in mirrored constraints). The 12 assertions work as a
  detection net only against bugs introduced asymmetrically. A
  developer "fixing" what they thought was a bug in BOTH would slip
  past undetected.

### Mutation E: extend property test to all small cases (coverage stress)

- **What**: ran `brute_count_ser` / `brute_count_strict_ser` on every
  case in `e13_boundary_map.CASES` with N≤5 committed, not just the
  hand-picked 6 in `PICK_NAMES`.
- **Hypothesis if the property test is comprehensive**: every case
  should agree, not just 6.
- **Result**: **4 disagreements out of ~33 cases**:

  | case | brute SER | E13 SER | brute strict | E13 strict |
  |---|---|---|---|---|
  | aborted predicate reader | 1 | **2** | 1 | **2** |
  | delete-removes-from-pred-result | 2 | **4** | 1 | 1 |
  | WRITE-DELETE-WRITE-NULL (real-time) | **12** | 6 | **1** | 0 |
  | S2-shape DELETE pred=neq,v,0 sequential | 2 | **4** | 1 | 1 |

- **Diagnosis of each**:
  - `aborted predicate reader`: counting.py inflates by aborted-tx
    `pos[]` freedom (1 committed × 2 positions = 2). Documented
    self-inconsistency: `n_total=N!` over committed-only, but `pos[]`
    enumeration over all txs. Brute is structurally correct.
  - `WRITE-DELETE-WRITE-NULL`: a real semantics bug in counting.py's
    NULL-read encoding. The encoding requires every non-DELETE writer
    to be outside `[delete_tx, reader]`, but PG row-state semantics
    say a WRITE *inside* that window is a no-op (key already absent).
    Hand-trace: T1 makes key absent; T0/T2 are WRITE-on-absent (no-op);
    T3=NULL iff T1<T3, satisfied by 12 of 24 perms. counting.py
    excludes 6 of those 12 incorrectly. Strict-SER off-by-one too.
  - `delete-removes-from-pred-result`, `S2-shape neq,v,0`: similar
    pred-read encoding overconstraint, count factor of 2.

- **Verdict**: SEVERELY WEAKENS_CLAIM. The property test's PICK_NAMES
  list is a curated 6 of ~33 small cases, and the **other 27 contain
  4 cases where counting.py is genuinely wrong**. The "PASS (12
  assertions on 6 cases)" headline is a sample bias, not a proof of
  correctness.

  Two of the four (aborted-tx pos inflation + WRITE-DELETE-WRITE-NULL
  semantics) are **fresh bugs not surfaced in R1**. Both would be
  caught the moment PICK_NAMES is widened.

### Mutation F: reproduce `24→73` (event-rank IDIN) from R1

- **What**: re-implemented event-rank SI counting (joint 2N permutation
  of starts+commits, blocking on integer values then on event-rank).
- **Hypothesis**: if the doc paragraph's `73` is reproducible, my
  re-derivation should hit 73 too.
- **Result**:
  - `read-only predicates`: doc 6, replicated 6 ✓
  - `S2-shape DELETE pred=all sequential`: doc 9, replicated 9 ✓
  - `INSERT-DELETE-INSERT-NULL`: doc **73**, replicated **108** ✗
- **Note**: I tried two blocking strategies (integer-value blocking
  with `max=4000` and event-rank-flip blocking with `max=20000`,
  120s budget). Both terminate at 108 distinct event-rank sequences.
  Without R1's exact code I cannot say whether R1 hit a partial cap or
  used a different definition.
- **Verdict**: WEAKENS_CLAIM (the specific number `73` is not
  reproducible from the same module). Doc paragraph's *qualitative*
  claim ("different projection ⇒ different headline") survives. The
  *quantitative* `73` may be an R1 artifact. Doc faithfully repeats
  R1, but R1 is not fully verifiable.

### Mutation G: ApproxMC residual

- **What**: `grep -rn "approxmc\|pyapproxmc"` over `src/`, `scripts/`,
  config files.
- **Result**: zero matches in any `.py` file. One match in
  `requirements.txt:17` (`pyapproxmc==4.1.24`) — dependency is still
  declared but never imported. No transitive path I can find.
- **Verdict**: SUPPORTS_CLAIM. ApproxMC is genuinely gone from the
  code path. The stray requirements.txt line is dead weight, not a
  silent re-import vector.

## Forensic-question stress test

The experimenter claims `S2-shape DELETE row 5` SER=1 vs SI=3 is
operationally meaningful: it explains "how much weaker than promised
the observed behavior is."

Stress: in this case, the binary verdict for all 4 levels is "consistent."
There's no anomaly to forensically explain. The count adds:
"SER pinpoints a single order; SI admits 3 snapshot-time placements."

That's a quantitative statement of "how informational the observation
is at each level." It is real information beyond the verdict, but it's
**modest** — it can equivalently be expressed as `fraction = count / N!`,
which is "the determinacy of the observation under that level."

Counter-example: take IDIN. Verdict is "SER yes, strict-SER no." Count
adds "12/24 SER orders, 0 strict-SER orders, 24/24 SI commit-orders."
The "24/24" tells you "SI imposes no constraint at all here" — which is
qualitatively useful, since otherwise you'd think SI was doing work.
This is the most defensible application of the count.

But: a verdict-watcher already has access to `count = 0 / count > 0`
(consistent yes/no). The novel bit is "exactly N!/N! = 1.0" vs
"strictly between 0 and 1." That's one extra bit of information per
level, dressed up as a count. The "isolation uncertainty measure"
framing the experimenter abandoned is right to be abandoned; the
"observation-ambiguity-under-projection count" framing is honest but
narrow.

- **Verdict**: PARTIALLY SUPPORTS_CLAIM. The forensic narrative is
  not vacuous — it adds a quantitative dimension beyond binary
  verdicts — but its operational utility is closer to "useful for
  qualitative explanation" than "novel diagnostic instrument." The
  experimenter's own "forensic-not-predictive" caveat is right.

## Summary

| Claim | Verdict |
|---|---|
| ApproxMC genuinely gone | SUPPORTS |
| Property test exercises what it claims | PARTIAL — exercises 6 cases, misses 27 |
| 12 assertions fail under known-bug mutation | SUPPORTS for asymmetric mutations (A,B,C); FAILS for correlated mutation (D) |
| Projection-doc paragraph numbers are correct | PARTIAL — `6` and `9` reproducible; `73` is not, my re-derivation gives 108 |
| Operationally-meaningful question holds | PARTIAL — adds a thin quantitative layer; modest information beyond verdict |
| 12-assertion PASS is for the right reasons | PARTIAL — PASS confirmed by independence test (Mutation C) but the 6 cases were **selected** from a pool of 33, where 4 disagree |

## Defensibility verdict on H16-restated

The cleanup is **substantively but not fully** SUPPORTED. The cleanup
removed a real liability (ApproxMC) and added a real artifact (the
property test). However:

1. The property test's curated `PICK_NAMES` masks **4 cases where
   counting.py disagrees with the brute-force enumerator** — at least
   2 of which are real semantic bugs (WRITE-DELETE-WRITE-NULL undercount;
   aborted-tx `pos[]` inflation). The "12-assertion PASS" headline is
   a sample-bias artifact.
2. The doc paragraph's specific `73` number on IDIN under event-rank
   is not reproducible. The qualitative point survives; the literal
   number does not.
3. The independence (dual-mutation) test reveals the property test is
   blind to mirrored breakage — but that's expected for any property
   test, and the brute-force enumerator's PG row-state simulator is
   genuinely independent for asymmetric bugs.
4. The forensic interpretation is real but thin.

**Recommended actions for R3** (for the experimenter, not within scope
of this red-team):

- Widen `PICK_NAMES` to include all small-N cases.
- Investigate the 4 mismatches: confirm WRITE-DELETE-WRITE-NULL is a
  real counting.py bug; if so, fix the NULL-read encoding to honor
  WRITE-on-absent no-op semantics. Decide whether the aborted-tx pos[]
  inflation is the correct measurement (then drop n_total=N!-over-
  committed, which is misleading) or a bug (then project pos[] over
  committed only).
- Either reproduce the `73` number with documented blocking strategy
  or replace with `108` (or the actual exhaustive count).
- Drop `pyapproxmc` from `requirements.txt`.

## Constraints honored

- All mutations reverted. `git status` clean against `e2bdd52`.
- No commits to experimenter's branch.
- No OS processes killed.
- Report at `RED_TEAM_H16_COUNTING_R2.md`.
