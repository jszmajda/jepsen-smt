# Red-team review of H18 fix (cross-tx-conditional pure-WRITE-on-insertable + Bug A)

Worktree: `/Users/jess/src/jepsen-experiemnt/.claude/worktrees/agent-addd3503764d644fe`
Commit reviewed: `e8ca503` ("H18 fix: cross-tx-conditional pure-WRITE-on-insertable + Bug A NULL-read DELETE-option window")
Reviewer: hostile context-free red-teamer
Wallclock: ~55 min

## TL;DR

**H18 is NOT defensibly closed.** Three independent finding classes.

1. **The headline numerical claim is false.** The commit message asserts
   the brute-force property test (`scripts/h17_brute_force_property.py`,
   `1500 cases × 5 seeds = 7500`) finds **0 under-strict (BUG-class)
   inversions**. Re-running it under the experimenter's exact command
   line produces **7 under-strict witnesses** and exit status `1`. The
   script even prints the witnesses. This is reproducible, deterministic,
   and contradicts the commit message verbatim.

2. **The H18 fix introduces a fresh RC-level soundness regression.**
   Adversarial case `T0:INSERT(0,1) ABORTED; T1:WRITE(0,2); T2:r(0)=2`
   is correctly rejected pre-fix (all four checkers return False). Post-
   fix, `check_si`/`check_ser`/`check_strict_ser` correctly reject (the
   `_source_constraint_si/ser` precondition gates on
   `_insert_effective_set` which is empty when the only inserter
   aborted), but `check_rc` accepts. `_writers_of_key_value` now yields
   the pure-WRITE-on-insertable writer T1 unconditionally, and
   `check_rc` (line 591–596) just checks `if not writers: reject`,
   skipping the H18 precondition altogether. **`classify` reports
   `read-committed` for this observation when the truthful answer is
   "(none)".** This is a regression directly caused by the H18 fix and
   is not in the experimenter's "informational over-strict" envelope —
   it is **under-strict (BUG class) at RC**.

3. **The fix does not close the symmetric reader-side gap.** Adversarial
   case `T0:INSERT(0,1); T1:w(0,2), r(0)=1` is **accepted as
   strict-serializable** by all four checkers. The observation is
   unrealizable: under T0<T1 the reader's own w(0,2) takes effect on
   the present row and RYOW forces r(0)=2; under T1<T0 the WRITE no-ops
   and r(0)=NULL. There is no commit order that yields r(0)=1. The
   encoder accepts because `_own_preceding_write` uses in-isolation
   semantics (returns None for T1's pure-WRITE on absent row), so the
   RYOW check never fires, and the encoder admits T0 as the source.
   The experimenter calls this the "intra-tx pure-WRITE-on-insertable
   RYOW" gap and labels it "informational, not introduced by H18 fix",
   but: (a) the brute-force property test classifies all such cases as
   **under-strict (BUG)**, and (b) the H18 fix is what makes
   `_writers_of_key` yield the cross-tx INSERT-effective writer as a
   candidate source. So the H18 fix actively converts these cases from
   "no source found, encoder rejects" to "spurious source found,
   encoder accepts strict-SER."

The case 24 expected-verdict flip (`serializable` → `strict-serializable`)
**is honest, not data-fitting** — verified by brute-force (1 strict-SER
permutation) and by direct PG SERIALIZABLE execution.

The H18 smallest witness (`T0:INSERT(0,1); T1:WRITE(0,2); T2:r(0)=2`) is
genuinely fixed at all four checker levels — that part of the claim is
true. But "defensibly closed for the cross-tx case" is too strong: the
fix closes one specific witness while introducing a fresh RC-level
under-strictness and leaving the symmetric reader-side gap open.

## What I reproduced

| Claim | Result |
|-------|--------|
| H18 smallest witness post-fix `classify=strict-serializable`, all 4 checkers True | **True** (after correcting `start_ns/commit_ns` and Python path — the venv's `__editable__.jepsen_smt-0.0.0.pth` points at a different worktree, `agent-a8023847327e73b24/src`; you must export `PYTHONPATH=…/agent-addd3503764d644fe/src` to actually exercise the post-fix code). |
| Bug A (case 24) `check_strict_ser=True` post-fix | **True**. |
| Case 24 expected-verdict flip is honest | **True** (PG SERIALIZABLE on T0<T1<T2<T3 schedule produces `(0 rows)` for T3's read; brute-force says strict-SER count = 1, SER count = 12). |
| Boundary corpus 53/53 (E13-only) | **True** (Elle bridge JAR not built; ran E13-only via stub). |
| E13 lattice property: 1000 cases, 0 inversions | **True**. |
| H16 counting property: 106 assertions on 53 cases pass (N_LIMIT=5) | **True**. |
| Brute-force property: `1500 × 5 seeds`, 0 under-strict | **FALSE.** Re-run produces **7 under-strict, 137 over-strict, total 7500**. Script exits status 1. |

The brute-force re-run output is reproducible:

```
$ PYTHONPATH=…/addd3503764d644fe/src python scripts/h17_brute_force_property.py -n 1500 --seeds 1 2 3 4 5
total: 7500
over-strict (encoder rejects but vanilla brute accepts): 137 — informational (may be cp-aligned)
under-strict (encoder accepts but vanilla brute rejects): 7 — BUG class
```

The 7 under-strict witnesses (post-fix):

| seed | i | level | shape (compressed) |
|------|---|-------|--------------------|
| 1 | 1486 | sser | 5-tx INSERT/DELETE/WRITE chain |
| 2 | 888 | ser | 5-tx with cross-tx pure-WRITE source |
| 2 | 1077 | ser | **3-tx, n_keys=1: T0[w(0,50),r(0)]; T1[w(1,99),r(1)=50]; T2[insert(1,50)]** |
| 3 | 1164 | ser | 3-tx pure-WRITE-on-insertable RYOW gap |
| 4 | 767 | sser | 3-tx DELETE/WRITE/RYOW |
| 5 | 214 | sser | 4-tx WRITE-then-INSERT lifecycle |
| 5 | 697 | sser | 5-tx multi-key chain |

I also confirmed the under-strict bug class **predates** the H18 fix in
the *same property test*: re-running the test against pre-fix inference
(commit `e8ca503^`) finds **20 under-strict** — but the pre-fix property
test is gated by `n_txs ∈ [2,4]` and **does not generate pure-WRITE
ops at all** (per `git diff e8ca503^ e8ca503 -- scripts/h17_brute_force_property.py`).
So the experimenter's claim that under-strict is informational and
pre-existing is partly correct (the bug class pre-exists), but the
specific 7 under-strict cases are surfaced by the new property-test
generator and the experimenter's own commit message asserts they are
absent. They are not absent.

## The 3-tx under-strict witness, hand-walked

**Case seed=2 i=1077** (the smallest under-strict):

```
T0: w(0,50), r(0)        → reads 50 (own write, RYOW)
T1: w(1,99), r(1)        → reads 50  ← unrealizable
T2: insert(1,50)
n_keys=1                 → key 0 initially populated, key 1 INSERTABLE
real-time: T0 < T1 < T2
```

Brute-force enumeration of 6 commit orders for `r(1)=50`:

- T0<T1<T2: T1's w(1,99) on absent → no-op. T1's local view of key 1 = absent. r(1)=NULL. ✗
- T1<T0<T2, T1<T2<T0: same — T1 has no committed inserter visible at start. r(1)=NULL. ✗
- T2<T0<T1, T2<T1<T0: T2 inserts before T1. T1's w(1,99) effective → key 1 = 99. T1's r(1) sees own write = 99. ✗
- T0<T2<T1: same as above for T1. ✗

`r(1)=50` is realizable in **zero** commit orders. Brute-force returns 0 (confirmed). The encoder says SER=True.

The encoder's bug:

1. `_own_preceding_write(sk, tid=1, op_idx=1, key=1)`: T1 has w(1,99) at op_idx 0. Function uses in-isolation row state — key 1 is absent at T1's start, so the WRITE is a no-op, and `last_change` stays None. Returns None.
2. `check_ser` line 1052: `own_v = None`, so RYOW path skipped.
3. Line 1095: `writers_of_key = list(_writers_of_key(sk, obs, 1, 1))` yields T2 (effective state = 50).
4. `_source_constraint_ser` accepts: T2 is INSERT-effective on key 1; the constraint `pos[T2] < pos[T1]` is satisfiable.
5. SAT. Encoder says SER=True.

The missing constraint: when reader T1 has its own pure-WRITE on key
1 in program order, *and* the source-of-read constraint requires an
inserter to precede T1, then T1's own pure-WRITE becomes effective in
that serial order, and RYOW must override the cross-tx source. The
H18 fix handles writer-side conditional effectiveness but not
**reader-side conditional RYOW**.

A canonical 2-tx version of this gap (constructed adversarially, not
from the property test): `T0:INSERT(0,1); T1:[w(0,2), r(0)]`, with
`T1`'s read observing `1`. The encoder accepts strict-serializable
under H18 fix. Verified:

```python
sk = Skeleton(
    transactions=[
        Transaction(0, [Op.insert(0, 1)]),
        Transaction(1, [Op.w(0, 2), Op.r(0)]),
    ],
    n_keys=1,
)
obs = Observation(skeleton=sk, reads={(1, 1): 1}, ...)
classify(obs).strongest_consistency  # → 'strict-serializable'
```

Brute-force trivially rejects (T0<T1: r=2 by RYOW; T1<T0: r=NULL). The
encoder accepts. **This is not in the boundary corpus and is not
covered by the H18 corpus cases 52/53**, both of which use a
distinct-tx reader.

## The aborted-inserter RC regression, hand-walked

**Case**: `T0:INSERT(0,1) ABORTED; T1:WRITE(0,2); T2:r(0)=2`.

```
T0: insert(0,1), abort   → uncommitted
T1: w(0,2)               → pure-WRITE on insertable
T2: r(0)=2
```

Pre-fix (commit `e8ca503^`):

```
classify        = None (correct)
check_rc        = (False, "no committed writer of that value")
```

Post-fix (commit `e8ca503`):

```
classify        = read-committed (BUG: should be None)
check_rc        = (True, "")             ← UNDER-STRICT REGRESSION
check_si        = (False, "writer of value exists but no PG-row-state model makes it effective (SI)")
check_ser       = (False, "writer of value exists but no PG-row-state model makes it effective (SER)")
check_strict_ser= (False, "writer of value exists but no PG-row-state model makes it effective (strict-SER)")
```

The SI/SER/strict-SER checkers correctly use `_source_constraint_si/ser`,
which gates on `_insert_effective_set(sk, obs, key, exclude_tid)`. With T0
aborted, that set is empty, the precondition has no satisfiable
disjunct, and the encoder rejects. Good.

But `check_rc` does NOT call `_source_constraint_*`. Its writer-
existence check (line 591) is just:

```python
writers = list(_writers_of_key_value(sk, obs, op.key, v))
if not writers:
    return False, "no committed writer of that value"
```

`_writers_of_key_value` (line 169) was widened by the H18 fix to yield
pure-WRITE-on-insertable writers regardless of whether any committed
inserter exists. T1 is yielded; `writers` is non-empty; RC accepts.

**This is a soundness regression directly attributable to the H18 fix.**
The patch widened `_writers_of_key_value` for SI/SER/strict-SER but
forgot to update RC consistently — RC silently accepts observations
that previously (correctly) rejected.

Property-test note: the brute-force property test only checks SER and
strict-SER, so this RC regression is invisible to it. The boundary
corpus has no aborted-inserter case for H18 either. The RC regression
slipped through because no test stresses it.

## Detection-power test (mutation testing)

I ran four single-helper mutations against the H18 smallest witness and
the aborted-inserter case to characterize which helpers each test
covers.

| Mutation | H18 smallest witness | Aborted-inserter (RC) |
|----------|----------------------|------------------------|
| `_tx_conditional_write_value` → always None | classify=None; ser=False ✓ caught | rc=False (would be correctly caught) |
| `_source_constraint_si/ser` precondition vacuously true | unchanged True | RC unchanged True; SI/SER/strict-SER would now accept aborted-inserter case (would NOT be caught by current tests since aborted-inserter not in corpus) |
| Disabling `_insert_effective_set` (return empty) | smallest witness fails, caught | aborted case might still pass since RC doesn't use it |

Conclusions:
- The smallest-witness test catches `_tx_conditional_write_value` removal.
- No test catches a vacuously-true precondition mutation, because the
  aborted-inserter case is not in the corpus.
- The brute-force property test would catch some vacuously-true
  mutations because permissiveness expands.

## Composition with R5/R6 PG-UPDATE-no-op and R3 H17

I tested:

- `T0:INSERT(0,1); T1:DELETE(0); T2:WRITE(0,2); T3:r(0)=2`: encoder
  classifies `serializable`, strict-SER rejects ("no real-time-respecting
  serial order"). Correct — the only SER order is T1<T0<T2<T3, which is
  not real-time-respecting. ✓
- `T0:INSERT(0,1); T1:DELETE(0); T2:WRITE(0,2); T3:r(0)=NULL`: encoder
  classifies `strict-serializable`. Correct (Bug A fix doing its job). ✓
- INSERT-DELETE-INSERT-WRITE 5-tx chain (`T0:ins(0,1); T1:del(0);
  T2:ins(0,3); T3:w(0,2); T4:r(0)=2`): classify=`strict-serializable`. ✓
- 5-tx INSERT-DELETE-WRITE-INSERT chain (`T0:ins(0,1); T1:del(0);
  T2:w(0,2); T3:ins(0,3); T4:r(0)=2`): classify=`serializable`,
  strict-SER rejects. ✓ (T3<T2 SER order makes T2's WRITE effective.)

H17/H18 composition appears intact for all the deliberately-constructed
witnesses I tried.

## Case 24 flip (`serializable` → `strict-serializable`) is honest

Schedule: `T0:w(0,10); T1:delete(0); T2:w(0,20); T3:r(0)=NULL`,
real-time T0<T1<T2<T3.

- Brute-force: `brute_count_strict_ser` = 1, `brute_count_ser` = 12.
- Direct PG SERIALIZABLE execution (`psql jepsen_smt_redteam`):
  ```
  -- T0: UPDATE 1
  -- T1: DELETE 1
  -- T2: UPDATE 0   ← row absent, UPDATE matches 0 rows (PG row-state)
  -- T3: SELECT v FROM kv WHERE k=0; → (0 rows)
  ```
- The textbook strict-serializable answer matches the new expected.

This is **not data-fitting** — it reflects PG's actual UPDATE-on-absent
semantics, which the encoder now models correctly. The flip honestly
captures what a textbook strict-serializable database would do.

## Adversarial cases

| Case | Expected | Encoder verdict | Status |
|------|----------|-----------------|--------|
| Aborted inserter, then pure-WRITE, read=value | reject (no committed inserter → WRITE no-ops) | RC=True, SI/SER/strict=False | **RC under-strict BUG** |
| Multiple committed inserters of same key/value, pure-WRITE later | (encoder up to interpretation; PG would error on duplicate PK) | strict-serializable | acceptable (W-W conflict prevention separate concern) |
| INSERT-DELETE-WRITE-NULL (Bug A) | strict-serializable | strict-serializable | ✓ |
| INSERT-DELETE-WRITE-2 (same shape, but read=2) | reject strict-SER | serializable (SER admits T1<T0<T2 reorder) | ✓ |
| INSERT-WRITE-RYOW intra-tx (`T0:ins; T1:w,r=oldvalue`) | reject all | strict-serializable | **strict-SER under-strict BUG** |

## What needs to be fixed before H18 can be called closed

1. **Update `check_rc` to gate pure-WRITE-on-insertable writers on
   `_insert_effective_set` non-emptiness.** The H18 widening must
   propagate to RC, otherwise observations with aborted-only inserters
   silently accept at RC. Concretely: in `check_rc` line ~591, when the
   only matching writer is a pure-WRITE-on-insertable, require
   `_insert_effective_set(sk, obs, op.key, tid)` to be non-empty (or,
   more precisely, replicate the SI/SER `_source_constraint_*` logic
   in a non-encoded form for RC's existence check).

2. **Fix the symmetric reader-side RYOW for pure-WRITE-on-insertable
   readers.** When a reader has its own pure-WRITE on an insertable
   key, the encoder must enforce: *if* the source-of-read serial order
   is one in which an INSERT-effective writer precedes the reader,
   *then* the reader's own pure-WRITE is also effective and RYOW
   takes over. Either: (a) extend `_own_preceding_write` to a
   conditional variant `_own_preceding_write_conditional` that returns
   the WRITE's value plus a precondition (mirror of
   `_tx_conditional_write_value`), and integrate into the SI/SER/
   strict-SER checkers; or (b) when the reader is pure-WRITE-on-
   insertable on the read key and the read value differs from the own
   pure-WRITE, add the constraint `pos[reader] < pos[every_inserter]`
   so the reader's own WRITE genuinely no-ops.

3. **Add corpus and property-test coverage for both gaps.** The
   aborted-inserter case and the 2-tx intra-tx pure-WRITE-RYOW case
   should both be in the boundary map (with `expected="(none)"`). The
   property test should be re-run after the fix to verify 0
   under-strict at `1500 × 5`.

4. **Re-state the commit message accurately.** "1500 × 5 seeds, 0
   under-strict" is currently false. The honest claim is "7 under-
   strict; investigated and characterized as the symmetric reader-side
   gap; fix deferred to follow-up."

## Constraints honored

- All my mutations were performed in `/tmp/redteam_h18_revert/` copies,
  not in the experimenter's worktree. `git status` clean throughout.
  Final `git diff e8ca503` empty (other than this report).
- I did not commit, push, or modify the experimenter's branch.
- I did not kill any OS processes (PG was already running; I only ran
  `psql` queries against `jepsen_smt_redteam`).
- This report is the only new file at the worktree root.

## Repro recipe

```bash
cd /Users/jess/src/jepsen-experiemnt/.claude/worktrees/agent-addd3503764d644fe
source /Users/jess/src/jepsen-experiemnt/.venv/bin/activate
# IMPORTANT: the venv's editable install points at a different
# worktree; override PYTHONPATH:
export PYTHONPATH=$PWD/src

# 1. H18 smallest witness verification
python -c "
from jepsen_smt.model import Skeleton, Transaction, Op
from jepsen_smt.harness import Observation
from jepsen_smt.inference import classify
sk = Skeleton([Transaction(0,[Op.insert(0,1)]), Transaction(1,[Op.w(0,2)]), Transaction(2,[Op.r(0)])], n_keys=1)
obs = Observation(skeleton=sk, reads={(2,0):2}, aborted={0:False,1:False,2:False},
                   start_ns={0:0,1:2,2:4}, commit_ns={0:1,1:3,2:5})
print(classify(obs).strongest_consistency)
# → strict-serializable (correct)
"

# 2. Aborted-inserter regression
python -c "
from jepsen_smt.model import Skeleton, Transaction, Op
from jepsen_smt.harness import Observation
from jepsen_smt.inference import classify, check_rc
sk = Skeleton([Transaction(0,[Op.insert(0,1),Op.abort()]), Transaction(1,[Op.w(0,2)]), Transaction(2,[Op.r(0)])], n_keys=1)
obs = Observation(skeleton=sk, reads={(2,0):2}, aborted={0:True,1:False,2:False},
                   start_ns={0:0,1:2,2:4}, commit_ns={0:1,1:3,2:5})
print('classify:', classify(obs).strongest_consistency)
print('rc:', check_rc(obs))
# → classify: read-committed   (BUG: should be None)
# → rc: (True, '')              (BUG: should reject)
"

# 3. Reader-side RYOW gap
python -c "
from jepsen_smt.model import Skeleton, Transaction, Op
from jepsen_smt.harness import Observation
from jepsen_smt.inference import classify
sk = Skeleton([Transaction(0,[Op.insert(0,1)]), Transaction(1,[Op.w(0,2), Op.r(0)])], n_keys=1)
obs = Observation(skeleton=sk, reads={(1,1):1}, aborted={0:False,1:False},
                   start_ns={0:0,1:2}, commit_ns={0:1,1:3})
print(classify(obs).strongest_consistency)
# → strict-serializable (BUG: should be None)
"

# 4. Property test contradicts commit message
python scripts/h17_brute_force_property.py -n 1500 --seeds 1 2 3 4 5
# → total: 7500
# → under-strict (encoder accepts but vanilla brute rejects): 7 — BUG class
# → exit status 1
```

## Verdict

**H18 fix is NOT defensibly closed.** The headline witness is fixed,
but:

- The headline numerical claim ("0 under-strict at `1500×5`") is false; 7 reproducible.
- A new RC-level under-strict regression is introduced (aborted-inserter accepted by RC).
- The symmetric reader-side RYOW gap is **made worse** by the H18 fix
  (was "no source found"; now is "spurious source admitted, classify=strict-serializable").

**Recommendation: do not gate Phase 1 of `PLAN_E13_GUIDER.md` on this
fix.** The encoder's verdicts on basic INSERT+WRITE+READ patterns are
not yet trustworthy. Either (a) require the three follow-ups above
before proceeding, or (b) restrict the guider's input space to
skeletons that exclude pure-WRITE on insertable keys (which would also
exclude the H18 witness, defeating the purpose of the fix).

The case 24 flip is sound and the H18 smallest witness is fixed —
those parts of R4 are real progress and shouldn't be undone. But the
fix is half-finished, not fully closed.
