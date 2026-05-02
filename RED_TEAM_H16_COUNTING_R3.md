# Red-team review of H16 counting fixes (Round 3)

Reviewing `9c1ea0b`: 4 R2-disagreement fixes + widened property test +
73→108 doc fix + flagged latent inference.py finding. Baseline:
property test PASS (96 assertions on 48 cases) and E13 boundary map
all 48 verdicts match expected.

## Methodology

1. Reproduced demo (`scripts/h16_counting_demo.py`), property test
   (`scripts/h16_counting_property.py`), and E13 boundary map
   (`scripts/e13_boundary_map.py`). All clean at baseline.
2. **Mutation-detection tests** on each of the 3 R3 fixes individually
   (Mutations 1–3); also tested the helper itself (Mutation 4).
3. **Independent re-derivation of `108`** for IDIN event-rank: fresh
   8-event Python brute-force, no shared code with counting.py.
4. **Adversarial cases not in the corpus** (N=3, N=4, N=5): mixed
   populated/insertable keys, all-INSERT chains, INSERT+pure-WRITE
   compositions, aborted-middle, cyclic INSERT/DELETE on different
   keys.
5. **Independent verification of the inference.py latent finding**:
   ran `check_strict_ser` directly on case 24's observation; hand-walked
   the constraint set; constructed smaller witnesses.
6. All mutations reverted; `git status` clean against `9c1ea0b`.

## Mutations attempted

### Mutation 1: revert NULL-read DELETE-option fix

- **What**: in `_build_ser_solver`, replace the new `for m in insert_eff`
  loop in the NULL-read DELETE option with the pre-R3 `for (m, _val)
  in writers_of_key if _val != DELETE_SENTINEL` loop. Restores the
  R2-era buggy behavior of excluding all non-DELETE writers from
  the (delete, reader) window.
- **Hypothesis**: case 24 (WRITE-DELETE-WRITE-NULL) should fail.
- **Result**: 2 mismatches, both on case 24:
  - `WRITE-DELETE-WRITE-NULL: brute SER=12 but E13 SER=6`
  - `WRITE-DELETE-WRITE-NULL: brute strict-SER=1 but E13 strict-SER=0`
- **Verdict**: SUPPORTS. The widened property test catches the case-24
  bug exactly as predicted, with the exact pre-R3 numbers.

### Mutation 2: revert predicate matching-value DELETE-position fix

- **What**: in `_build_ser_solver`'s predicate-read matching-value
  branch (line ~414), replace the `if not w_is_insert_eff and
  initially_pop_k: cond.append(pos[m] >= pos[tid])` branch with the
  pre-R3 unconditional `pos[m] <= pos[w] OR pos[m] >= pos[tid]`.
- **Hypothesis**: cases 19 and 27 should fail.
- **Result**: 2 mismatches, exactly cases 19 and 27:
  - `delete-removes-from-pred-result: brute SER=2 but E13 SER=6`
  - `S2-shape DELETE pred=neq,v,0 sequential: brute SER=2 but E13 SER=6`
- **Verdict**: SUPPORTS. The matching-value fix is independently
  detection-tested and lands precisely on the R2 disagreements.

### Mutation 3: revert pos[] over-committed projection

- **What**: replace the new `pos[]` allocation (committed-only with
  IntVal placeholders for aborted) with the pre-R3 `pos = [z3.Int(...)
  for i in range(N)]; pos[i] >= 0; pos[i] < N; Distinct(*pos)` over
  all txs.
- **Hypothesis**: case 10 (aborted predicate reader) should fail.
- **Result**: 2 mismatches, both on case 10:
  - `aborted predicate reader: brute SER=1 but E13 SER=2`
  - `aborted predicate reader: brute strict-SER=1 but E13 strict-SER=2`
- **Verdict**: SUPPORTS. The aborted-tx pos[] fix is independently
  detected and lands precisely on R2's case-10 disagreement.

### Mutation 4: drop INSERT-op requirement in `_insert_effective_set`

- **What**: change the helper from `INSERT-effective writers (must have
  INSERT op AND non-DELETE effective state)` to `non-DELETE-effective
  writers (any tx whose effective state is non-DELETE)`. This widens
  the set to include pure-WRITE writers.
- **Hypothesis**: 3 of the 4 disagreements should re-appear (cases 24,
  19, 27 — case 10 unaffected, since it's a pos[] bug).
- **Result**: 4 mismatches:
  - `delete-removes-from-pred-result: brute SER=2 but E13 SER=4`
  - `WRITE-DELETE-WRITE-NULL: brute SER=12 but E13 SER=6`
  - `WRITE-DELETE-WRITE-NULL: brute strict-SER=1 but E13 strict-SER=0`
  - `S2-shape DELETE pred=neq,v,0 sequential: brute SER=2 but E13 SER=4`
- **Verdict**: SUPPORTS. The helper's INSERT-op filter is precisely
  load-bearing for cases 24, 19, 27 — confirming these three are
  the same bug-class. Case 10 is independent.

### Mutation E: independent reproduction of `108` (IDIN event-rank)

- **What**: from-scratch 8-event Python enumeration:
  - Each event = (tx_id, kind ∈ {start, commit}); enumerate all 8!
    permutations.
  - Filter by start[i] < commit[i] for each tx.
  - Filter by SI WW-conflict: for each pair (i, k) of writers on
    shared keys, NOT (start[i] < commit[k] AND start[k] < commit[i]).
  - Filter by NULL-read constraint at T3 (insertable key 0):
    EITHER no INSERT-effective writer commits before start[T3]
    OR DELETE T1 commits before start[T3] with no insert-eff in
    (T1.commit, start[T3]).
- **Result**: 108 valid event-rank sequences.
- **Verdict**: SUPPORTS. The doc's `108` is reproducible. R1's `73`
  was indeed an artifact (likely a partial enumeration cap).

### Mutation F: adversarial corpus (cases not in the boundary set)

Constructed 11 fresh cases at N=3, 4, 5 to probe areas the corpus
doesn't cover:

| case (N) | brute | E13 | match? |
|---|---|---|---|
| INSERT-WRITE-DELETE-NULL real-time (4) | 16 SER, 1 strict | 16 SER, 1 strict | OK |
| INSERT-INSERT-DELETE-NULL (4) | 12 SER | 12 SER | OK |
| Multi-key WRITE-DELETE-NULL (4) | 12 SER | 12 SER | OK |
| Cyclic INSERT-DELETE on 2 keys (4) | 10 SER | 10 SER | OK |
| Aborted-middle (4 with 1 aborted) | 4 SER | 4 SER | OK |
| INSERT(0,1)+DELETE(0)+INSERT(0,3)+W(0,5)+R(0)=5 (3 tx) | 1 SER | **0** | **FAIL** |
| INSERT-then-WRITE-then-read=2 (3 tx) | 1 SER | **0** | **FAIL** |
| insert+delete then WRITE then NULL (3) | 6 SER | 6 SER | OK |
| All-INSERT chain reading last/middle (4) | 6/6 | 6/6 | OK |
| Mixed-key pred-read insertable (3) | 3 SER | 3 SER | OK |
| Pure-WRITE chain (4) | 6 SER | 6 SER | OK |
| 5-tx INSERT-WRITE-DELETE-INSERT-R(=5) (5) | 24 SER | **30** | **FAIL** |
| 5-tx INSERT-WRITE-DELETE-INSERT-R(=2) (5) | 12 SER | **0** | **FAIL** |

Three brand-new disagreements found, all rooted in a **second latent
bug** (call it bug B) that the experimenter did NOT flag:

`_writers_of_key` (and `_tx_effective_state`) compute effective state
PER-TX-IN-ISOLATION. A tx with only `WRITE(k, v)` on an insertable
key has `_tx_effective_state = None` (because at the tx's start, the
row isn't present in isolation, so the WRITE no-ops). Therefore
`_writers_of_key` never yields this tx — even when, in serial
composition with an earlier INSERTer, the WRITE *would* succeed.

Smallest witness:
```
T0: INSERT(0, 1)
T1: WRITE(0, 2)
T2: READ(0) = 2
```
Brute SER = 1 (the only valid order: T0 < T1 < T2). E13 returns
0/SER, 0/strict-SER, with reason `read(0)=2 by tx 2 op 0: no
committed writer (SER)`. **`check_ser` rejects this clearly-strict-SER
history.** Both `inference.py` (`check_ser`, `check_si`,
`check_strict_ser` all `False`) and `counting.py` (`count_ser_orders
== 0`) carry the bug.

**Verdict**: SEVERELY WEAKENS. The R3 fix is structurally a partial
fix to the wrong layer. The helper `_insert_effective_set` is correct
*as far as it goes*, but it sits downstream of `_writers_of_key`,
which itself drops valid pure-WRITE writers when their isolated
effective state is None. The corpus's 48 cases happen to never
exercise this combination (insertable key + pure-WRITE writer of
matching value + reader of that value); the property test's 96
assertions all pass at baseline because the corpus has selection
bias against this shape.

### Mutation G: aborted-tx ordering counter-example check

- **Question**: could there be a legitimate counting use case where
  aborted-tx pos[] matters?
- **Result**: Adya's framework treats aborted txs as not-visible.
  Their writes never become committed state; their reads can be
  defined as seeing some snapshot but the snapshot is observation
  metadata, not a serial-order projection. The brute-force
  enumerator hardcodes aborted-tx snapshots = initial DB, which is
  thin (a real PG aborted tx mid-history would see committed state
  up to its snapshot point) but the corpus doesn't lean on
  aborted-tx reads being multiply-defined.
- **Verdict**: SUPPORTS. `n_total = (n_committed)!` projection is
  correct; aborted txs have no serial position. The brute-force's
  thin aborted-snapshot model would diverge from PG behavior on
  cases that test aborted-tx reads sensitively, but no such case
  exists in the corpus.

## Latent inference.py finding — independent verification

The experimenter flagged: `check_strict_ser` returns False on case 24,
where the case is actually strict-SER under PG row-state. This is the
NULL-read DELETE-option window bug, mirrored from counting.py.

### Verification

1. Ran `check_strict_ser` directly on case 24's observation:
   ```
   case: WRITE-DELETE-WRITE-NULL (real-time forces last)
   expected: serializable
   check_si: True, check_ser: True, check_strict_ser: False
   reason: no real-time-respecting serial order
   ```
   Confirmed: `check_strict_ser` returns False.

2. Hand-traced: under real-time T0 < T1 < T2 < T3 (forced by
   `commit_ns/start_ns`):
   - DB starts {0: 0} (key 0 initially populated).
   - T0 WRITE(0,10) on present → DB = {0: 10}.
   - T1 DELETE(0) → DB = {}.
   - T2 WRITE(0,20) on absent → no-op, DB = {}.
   - T3 reads NULL ✓.
   The case **IS** strict-SER under PG row-state. `check_strict_ser`
   wrongly rejects.

3. Hand-traced inference.py's strict-SER NULL-read encoding (lines
   1006–1020): the DELETE option requires every other writer m to
   satisfy `pos[m] <= pos[w_DELETE] OR pos[m] >= pos[reader]`. Under
   forced order pos = [0,1,2,3]: for m=T2 (pos=2), neither 2≤1 nor
   2≥3 — so the constraint is unsatisfiable. The encoder lacks the
   `_insert_effective_set` filter that `counting.py` now has.

4. The case's `expected: serializable` (i.e. NOT strict-SER) **also**
   reflects pre-PG-row-state semantics — the textbook expected and
   the encoder are co-wrong. Brute force says strict-SER=1.

**Verdict**: the experimenter's latent finding is REAL and CORRECTLY
characterized for case 24.

### But: there's a deeper latent bug the experimenter did NOT flag

The shape exposed by Mutation F's adversarial cases (INSERT-then-pure-WRITE-then-read) reveals **bug B** in `inference.py`'s helpers:

- `_tx_effective_state` returns None for a pure-WRITE tx on an
  insertable key (because in isolation the WRITE is a no-op on absent
  row).
- `_writers_of_key` filters by `effective is not None`, so this tx is
  never yielded.
- `check_ser`, `check_si`, `check_strict_ser`, `count_ser_orders` all
  treat the tx as "doesn't write key", and reject the value-read as
  "no committed writer".

**This is a soundness gap in `inference.py` that affects all four
top-level checkers, not just `check_strict_ser`.** Bug B is more
fundamental than the experimenter-flagged bug A (which only affects
case 24's specific shape); bug B affects ANY history with an
insertable key whose value is read after a cross-tx pure-WRITE
update.

### Verification of bug B in production checkers

```
T0: INSERT(0, 1); T1: WRITE(0, 2); T2: READ(0) = 2.

check_ser:        (False, 'read(0)=2 by tx 2 op 0: no committed writer (SER)')
check_si:         (False, 'read(0)=2 by tx 2 op 0: no committed writer of that value (SI)')
check_strict_ser: (False, 'read(0)=2 by tx 2 op 0: no committed writer (strict-SER)')

brute SER:        1   (only T0<T1<T2 valid)
count_ser_orders: 0
```

All four checkers agree the history is inconsistent at every level —
which is wrong. Strict-SER admits T0<T1<T2.

### Search of the boundary corpus for bug-B-exposing shapes

Grep for any case with: insertable key + at least one pure-WRITE
writer of a key + a read of that pure-WRITE's value. **Result:
zero matches in 48 cases.** The corpus has selection bias against
the shape that would expose bug B.

This means the "all 48 boundary cases match expected" claim — while
true — does not protect against bug B. The corpus does not exercise
the cross-tx PG-row-state interaction where one tx provides the
INSERT and another provides the pure-WRITE.

## Summary of attacks against the experimenter's claims

| Claim | Verdict |
|---|---|
| All 4 R2 disagreements are the same root cause | **PARTIALLY OVERTURNED**. 3 of 4 (cases 24, 19, 27) share `_insert_effective_set`. Case 10 (aborted-tx pos[]) is a separate fix. The R3 commit message and HYPOTHESES.md disposition do correctly distinguish the two — but the framing in the user-facing prompt ("all 4 traced to one root cause") oversimplifies. |
| `_insert_effective_set` filters correctly for the 4 cases | SUPPORTS. Mutation 4 confirms the helper's INSERT-op filter is precisely load-bearing for cases 24, 19, 27. |
| The 96-assertion property test catches each fix | SUPPORTS. Mutations 1, 2, 3 each produce clean, targeted assertion failures on the predicted cases. |
| The aborted-tx "drop entirely" framing is honest | SUPPORTS. No corpus case requires aborted-tx ordering to differ; brute-force agrees. |
| The `108` number is reproducible | SUPPORTS. Independent 8-event brute-force confirms 108. |
| The latent inference.py finding is real | SUPPORTS for case 24's specific shape (bug A). **But the framing is incomplete**: bug A is one symptom of a bigger soundness gap (bug B in `_writers_of_key` / `_tx_effective_state`), which the experimenter did not flag. |
| No regression on E13 boundary corpus | SUPPORTS. All 48 verdicts match expected. |

## New findings the experimenter did not surface

### Finding 1: bug B in `inference.py`'s `_writers_of_key` helper

A pure-WRITE tx on an insertable key has `_tx_effective_state = None`,
so it is never yielded as a writer. This causes false-negatives in
`check_ser` / `check_si` / `check_strict_ser` (and `count_ser_orders`)
on histories where one tx INSERTs and another tx pure-WRITEs and a
third reads the pure-WRITE's value.

**Smallest witness**: 3-tx, N=3:
```
T0: INSERT(0, 1); T1: WRITE(0, 2); T2: READ(0)=2.
brute SER = 1, all 4 production checkers return False.
```

This is a **soundness gap** in the production encoder — it rejects
histories that are clearly strict-SER. The bug A flagged by the
experimenter (case 24's check_strict_ser false-negative) is one
narrow manifestation of the same family of issue (PG row-state
semantics in cross-tx composition vs in-isolation effective state),
but bug B is more fundamental:

- Bug A: window constraint in NULL-read DELETE option, only
  `check_strict_ser` is affected, only on case 24's shape.
- Bug B: the writer-set helper itself drops valid writers,
  ALL FOUR production checkers (and counting.py via the helper)
  are affected, on ANY history with the INSERT+pure-WRITE+read shape.

The experimenter's R4 directive ("fix the same encoding bug in
inference.py's strict-SER NULL-read") would fix bug A but **leave
bug B untouched**. Bug B is structurally a separate fix.

### Finding 2: 5-tx overcount on the helper's positive shape

The `INSERT-WRITE-DELETE-INSERT-R(=5)` 5-tx case shows
`brute SER=24, E13 SER=30` — a +6 overcount. Property test
N_LIMIT=4 prevents the corpus from reaching this. The overcount
direction is opposite to bug B (which is undercount) — it's a
distinct issue.

### Finding 3: experimenter's "one root cause" framing oversimplifies

The R3 commit covers two structurally distinct fixes:
1. The PG-row-state semantics fix (helper + 3 encoding sites). Cases 24,
   19, 27.
2. The pos[] projection fix. Case 10.

Both are correct; both are needed; both have detection power. But
calling them "one root cause" is rhetorical. (The HYPOTHESES.md
disposition is more honest.)

## Defensibility verdict on H16 R3

The R3 fix is **substantively correct for the cases it claims to fix**:

- All 3 PG-row-state fixes (cases 24, 19, 27) are independently
  detection-tested and hit the right targets.
- The pos[] projection fix (case 10) is also independently
  detection-tested.
- The 96-assertion property test passes at baseline and fails
  predictably under each of the 3 mutations.
- The 108 doc number is independently reproducible.
- The 48-case boundary corpus has all expected verdicts.
- The aborted-tx framing is honest.

But: the R3 fix scope is **narrower than the bug-class it surfaces**.

- The widened property test discovered bug B at adversarial N=3 and
  reveals that `inference.py`'s `_writers_of_key` helper has a
  soundness gap (false-negatives on INSERT+pure-WRITE+read shape).
  This affects ALL FOUR production checkers, not just
  `check_strict_ser`.
- The boundary corpus has selection bias against this shape — 0/48
  cases test it.
- The experimenter's R4 directive ("fix encoding bug in
  `check_strict_ser`") would fix only bug A. Bug B requires a
  helper-level fix in `_writers_of_key` / `_tx_effective_state`.

**Recommended actions for R4**:

1. Adopt R3's `_insert_effective_set` semantics into `inference.py`'s
   `check_strict_ser` NULL-read encoding (the experimenter-flagged
   bug A). Re-evaluate case 24's `expected` (likely `strict-serializable`
   under PG row-state, not `serializable`).
2. **Additionally**: fix `_writers_of_key` / `_tx_effective_state` to
   not drop pure-WRITE writers on insertable keys. The current helper
   computes effective state per-tx-in-isolation, but cross-tx
   composition can make a pure-WRITE succeed when an INSERTer commits
   first. Either widen the helper to yield pure-WRITE writers
   (with the encoder using `_insert_effective_set` to filter by
   PG-row-state at constraint-emission time), or enrich the constraint
   set to model cross-tx row-presence directly.
3. Add the witness `T0 INSERT, T1 WRITE, T2 READ` to the boundary
   corpus as case 49. Once R4 lands, this case must verify as
   strict-SER. Run the property test again; bug B's failure should
   appear before the fix and disappear after.
4. Add 5-tx INSERT-WRITE-DELETE-INSERT-R(=2) and -R(=5) as additional
   property-test cases (with `N_LIMIT` raised or via dedicated probes)
   to catch both the undercount (=2) and the overcount (=5)
   manifestations.
5. Consider raising the property test's `N_LIMIT` to 5; brute-force
   on 120 perms is not slow.

## Constraints honored

- All mutations reverted; `git diff 9c1ea0b -- src/ scripts/` is
  clean (other than this report).
- No commits to experimenter's branch.
- No OS processes killed.
- Report at `RED_TEAM_H16_COUNTING_R3.md`.
