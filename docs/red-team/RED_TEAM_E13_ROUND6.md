# Red-team review of E13 vs Elle (round 6 — final convergence)

## Methodology

Round 6 is the convergence-confirmation pass after rounds 1-5. Brief:

1. **Fresh fuzzer at NEW seeds 7777, 8888, 9999** with broader skeleton
   sizes and all op kinds + predicate kinds with negative literals.
2. **Audit each prior round's fix is still load-bearing** by reverting
   in-process and re-running canonical regression cases.
3. **Hunt new bug classes**: multi-key INSERT-DELETE-INSERT chains,
   predicate-on-key, value=0 / value=DELETE_SENTINEL boundary, observation
   freshness, aborted-tx artifacts.
4. **Hermitage canonicals** as targeted probes (G1a, G1b, G1c, A2, A3,
   A5A, A5B, P2, P3).

Probes (in `scripts/_round6_*.py`, deleted at session end per the
red-team-script convention):

- **F1. Round-6 fuzzer at seeds 7777/8888/9999.** Up to 4 txns × 5 ops
  × 4 keys, 17 predicate kinds incl. negative literals + range/in_set
  boundary cases, multi-key chain bias, abort tail bias.
- **F2. Hand-crafted chain probes** (`_round6_chain_probe.py`): 14
  cases covering multi-key INSERT-DELETE-INSERT, predicate-on-key with
  DELETE, value=0 boundary, aborted-tx pred-read, same-tx INSERT-DELETE-
  INSERT and WRITE-DELETE-WRITE chains.
- **F3. Hermitage canonicals** (`_round6_hermitage.py`): 9 textbook
  anomaly cases.
- **F4. Cumulative load-bearing audit** (`_round6_loadbearing.py`):
  reverts rounds 2/3/5 fixes in-process; verifies rounds 1/4 indirectly
  via boundary-case regression.
- **F5. value=DELETE_SENTINEL collision probe** (`_round6_value_minus_one.py`,
  `_round6_neg_value_fuzz.py`): targeted check that user `Op.w(k, -1)`
  doesn't collide with internal DELETE marker.
- **F6. cross-tx PG-state-machine probe** (`_round6_writers_helper_bug.py`,
  `_round6_writers_helper_pred.py`): cross-tx parallel of round 5's
  intra-tx WRITE-after-DELETE no-op check.

Mutation budget: 1 mutation, applied to `src/jepsen_smt/inference.py`
(2 helpers rewritten + 1 new helper + sentinel-value change). Verified
via boundary corpus (33/33 unchanged), diverse corpus (120 cases, 2
documented disagreements unchanged), Hermitage (8/9 canonical ↔ G1c
expected discrepancy is a documented round-3 design choice), chain
probes (14/14), value=-1 probe (5/5 corrected), cross-tx PG-state probe
(4/4 corrected). Patch left in working tree uncommitted.

## Headline: round 6 found TWO new substantive bugs.

This is **not** a clean convergence. Round 6 surfaces two real
soundness gaps unique to round 6:

- **Bug 1: DELETE_SENTINEL=-1 collides with legitimate user values.**
  A user who writes the literal int -1 (i.e. `Op.w(k, -1)`) gets
  treated as if they had performed a DELETE. Both directions break:
  legitimate reads of -1 are rejected as "DELETE_SENTINEL leak", and
  unsound NULL reads after `w(k, -1)` are accepted as if a DELETE had
  occurred. Surfaced both via hand-crafted `_round6_value_minus_one.py`
  and confirmed at fuzzer scale (1 hit out of 26 clean cases at seed
  7777 with -1-biased value distribution).

- **Bug 2: cross-tx parallel of round-5's WRITE-after-DELETE no-op.**
  Round 5 fixed `_own_preceding_write` (intra-tx) to apply PG row-state
  semantics (WRITE-on-absent is a no-op). But `_writers_of_key` and
  `_writers_of_key_value` (used for **cross-tx** read justification)
  still picked the latest WRITE value regardless of intervening
  DELETEs. So a tx `[w(k, x), delete(k), w(k, y)]` was treated as a
  cross-tx writer of value `y` instead of effective DELETE.
  Failure modes: false-negative ACCEPT of impossible reads (T1 reads
  y → E13 says strict-ser; should be (none)) AND false-positive
  REJECT of legitimate NULL reads (T1 reads NULL → E13 says (none);
  should be strict-ser). Surfaced via hand-crafted probes; the chain
  probe `P6b` first caught it.

Both bugs have fixes applied in the working tree; both verified across
the regression suite.

## Convergence numbers

Per-seed fuzzer runs at the round-6 size envelope:

| Seed | Cases | Clean | E13≥Elle | E13 disagreements |
|------|-------|-------|----------|-------------------|
| 7777 (pre-fix) | 100 | 27 | 25 | 2 (1 was bug-1, 1 was E13 correctly catching phantom rw missed) |
| 7777 (post-fix-2) | 100 | 27 | 27 | 0 weaker; 4 cases where E13 catches phantoms rw misses (E13 stronger) |
| 8888 | 100 | 17 | 11 | 6 (all E13 correctly catching phantoms / lost-rows rw misses) |
| 9999 | 100 | 22 | 22 | 0 |

PG harness errors are 73-83% per seed — these come from the fuzzer
generating duplicate-key INSERTs or referencing rows that don't exist;
they're not classifier bugs.

After applying both round-6 fixes, **no remaining case where E13 is
weaker than rw or cp on the round-6 fuzzer corpus.** All 6 disagreements
in seed 8888 are E13 correctly catching phantom anomalies that
rw-register is structurally blind to (rw doesn't analyze predicate
reads or NULL reads on populated keys).

## Specific findings

### Finding 1: DELETE_SENTINEL=-1 collides with user value -1.

Internal sentinel `DELETE_SENTINEL = -1` is used to represent the
"deleted" row state. But the value space of legitimate user WRITEs
includes -1 (PostgreSQL `INT` columns accept -1). So the encoder
cannot distinguish `Op.w(k, -1)` (a real write) from `Op.delete(k)`
(a real delete).

Concrete failures (from `_round6_value_minus_one.py`):

```
P1: T0: w(0, -1), commit; T1: r(0)=-1
   Pre-fix:  E13=(none), notes='read returned DELETE_SENTINEL'
   Post-fix: E13=strict-serializable

P2: T0: w(0, -1), commit; T1: r(0)=NULL    (NOT consistent — w doesn't delete)
   Pre-fix:  E13=strict-serializable      (FALSE-NEGATIVE accept)
   Post-fix: E13=(none)                   (correctly rejected)

P3: T0: w(0, -1); T1: pr(gt,v,-2)=[(0,-1)]
   Pre-fix:  E13=(none) (rejects the legitimate row)
   Post-fix: E13=strict-serializable

P4: T0: w(0, -1), r(0)=-1                 (RYOW)
   Pre-fix:  E13=(none) (rejects own legitimate read)
   Post-fix: E13=strict-serializable

P5: T0: w(0, -1), r(0)=NULL               (RYOW violation, w isn't delete)
   Pre-fix:  E13=strict-serializable     (FALSE-NEGATIVE accept)
   Post-fix: E13=(none)
```

Confirmed at fuzzer scale: `_round6_neg_value_fuzz.py` at seed 7777
with values biased toward -1 produced 1 false-positive rejection out
of 26 clean cases (bug-1 leak fired).

#### Fix

Change the sentinel from int `-1` to a distinct string `"__DELETED__"`
that cannot equal any int the user might write. All `==`/`!=`
comparisons in the encoder continue to work (Python returns False for
`int == str` between distinct types), so no other code changes
required. Single-line change at `src/jepsen_smt/inference.py:50`.

```python
# Pre-fix:
DELETE_SENTINEL = -1
# Post-fix:
DELETE_SENTINEL = "__DELETED__"  # distinct from any int value
```

Verified:

- 5/5 P1-P5 cases corrected.
- Boundary corpus (33 cases): 33/33 unchanged.
- Diverse corpus (120 cases): 2 documented S1/S7 disagreements unchanged.
- Chain probes (14 cases): 14/14 unchanged.
- Round 5 load-bearing audit: all 5 prior fixes still load-bearing.
- Negative-value fuzz at seed 7777 (100 cases, value choices including -1):
  1 → 0 sentinel-leak rejections.

#### Why it didn't surface in rounds 1-5

Round 5's fuzzer value distribution was `[1, 50, 100, -5, 200]` —
specifically excluded -1. Round 6's expanded predicate set includes
boundary-of-zero predicates like `lt,v,0` and `range,v,-10,10` that
lit up the sentinel path, and the targeted hand-crafted probe
`_round6_value_minus_one.py` exposed it directly.

### Finding 2: cross-tx WRITE-after-DELETE no-op gap.

Round 5 fixed `_own_preceding_write` (intra-tx) to track row-state.
But `_writers_of_key(sk, obs, key, exclude_tid)` and
`_writers_of_key_value(sk, obs, key, value)` — both used by RC, SI,
SER, and strict-SER for **cross-tx** read justification — picked the
latest WRITE value op-by-op without applying the row-state machine.

So for a committed tx `T0 = [w(0, 1), delete(0), w(0, 2)]` with key 0
initially populated:

- True PG effective state: row 0 absent (DELETE_SENTINEL), because
  the second WRITE is a no-op on the absent row.
- Pre-fix `_writers_of_key(sk, obs, 0, exclude=1)` → `[(0, 2)]`
  (treats T0 as a writer of value 2).
- Post-fix → `[(0, DELETE_SENTINEL)]`
  (treats T0 as effectively a deleter).

Concrete failures (`_round6_writers_helper_bug.py`):

```
P1a: T0: w(0,1), delete(0), w(0,2); T1: r(0)=2
   Pre-fix:  E13=strict-serializable   (FALSE-NEGATIVE accept)
   Post-fix: E13=(none)

P1b: same T0; T1: r(0)=NULL
   Pre-fix:  E13=(none)
                "key is initially populated and no committed tx deletes it"
                (FALSE-POSITIVE reject of legitimate NULL)
   Post-fix: E13=strict-serializable

P2: T0: insert(0,1), delete(0), w(0,2); T1: r(0)=2
   Pre-fix:  E13=strict-serializable
   Post-fix: E13=(none)

P3: T0: w(0,99), delete(0), w(0,100); T1: r(0)=NULL
   Pre-fix:  E13=(none)  (FALSE-POSITIVE reject)
   Post-fix: E13=strict-serializable
```

Predicate-read variant (`_round6_writers_helper_pred.py`):

```
P1: T0: w(0,100), delete(0), w(0,200); T1: pr(eq,v,200)=[(0,200)]
   Pre-fix:  E13=strict-serializable   (FALSE-NEGATIVE accept of impossible row)
   Post-fix: E13=(none)

P2: same T0; T1: pr(eq,v,200)=[]
   Pre-fix:  E13=serializable (rejects strict-ser real-time order)
   Post-fix: E13=strict-serializable
```

#### Fix

Add new helper `_tx_effective_state(sk, tid, key)` that runs the
same row-state machine as `_own_preceding_write` over all of tid's
ops (not just preceding ones). Rewrite `_writers_of_key_value` and
`_writers_of_key` to use it.

```python
def _tx_effective_state(sk, tid, key):
    """Compute tx's effective committed state for key under PG
    row-state semantics (WRITE-on-absent = no-op)."""
    initial_present = _is_initially_populated(sk, key)
    present = initial_present
    last_change = None
    for op in sk.transactions[tid].ops:
        if op.kind == OpKind.WRITE and op.key == key:
            if present:
                last_change = op.value
        elif op.kind == OpKind.INSERT and op.key == key:
            present = True
            last_change = op.value
        elif op.kind == OpKind.DELETE and op.key == key:
            present = False
            last_change = DELETE_SENTINEL
    return last_change
```

Verified:

- 4/4 cross-tx probes corrected.
- 14/14 chain probes (originally 13/14; P6b now passes).
- Boundary corpus (33 cases): 33/33 unchanged.
- Diverse corpus (120 cases): 2 documented disagreements unchanged.
- Round 5 fix still load-bearing on its canonical case.
- Seed 7777 fuzzer disagreement count (post-both-fixes): 0 weaker-than-Elle.

#### Why it didn't surface in rounds 1-5

Round 5's fix focused on intra-tx (`_own_preceding_write`). The
cross-tx helpers were not touched because round-5's fuzzer +
hand-crafted probes happened to hit the bug only in shapes where the
intra-tx encoder's RYOW short-circuit captured it. Round 6's chain
probe `P6b` (same-tx WRITE-DELETE-WRITE-r=2) appeared to be intra-tx,
but the encoder routes through `_writers_of_key_value` because
`_own_preceding_write(op_idx=3)` returns DELETE_SENTINEL (non-matching
own_v ≠ v), then falls through to find a "committed writer of value 2".
That fall-through hits the cross-tx helper bug. Once exposed via
chain probes, the cross-tx hand-crafted probe straightforwardly
demonstrates the bug.

### Finding 3: All five prior fixes (rounds 1-5) verified independently load-bearing.

`_round6_loadbearing.py` reverts rounds 2/3/5's fix functions in-process
and re-runs the canonical case for each. Rounds 1/4 are verified
indirectly via boundary cases 26-27 (round 1) and case 30/31 (round 4).

| Round | Fix                                     | Pre-fix verdict        | Post-fix verdict | Load-bearing |
|-------|-----------------------------------------|------------------------|------------------|---------------|
|   1   | DELETE in pred-read encoder             | regression covered     | strict-ser       | YES (boundary 26-27) |
|   2   | empty in_set SQL gen                    | `v IN ()` SQL error    | `1 = 0` no rows  | **YES**       |
|   3   | multi-write same-key (LWW)              | s-ser (intermediate)   | (none)           | **YES**       |
|   4   | DELETE_SENTINEL leak via predicate_matches | regression covered  | strict-ser       | YES (boundary 30-31) |
|   5   | WRITE-after-DELETE no-op (intra-tx)     | (none)                 | strict-ser       | **YES**       |

All round-1/2/3/4/5 fixes still individually load-bearing on the
round-6 codebase. Round 6's fixes (findings 1, 2) extend the
round-3/round-5 family of "PG semantics" fixes.

### Finding 4: Hermitage canonicals — E13 catches 8/9, with one documented design choice.

| Hermitage | Expected | E13 verdict | Disposition |
|-----------|----------|-------------|-------------|
| G1a (read uncommitted) | (none) | (none) | OK |
| G1b (intermediate read) | (none) | (none) | OK |
| **G1c (circular info flow)** | (none) per Adya | **rc** | Documented design choice (round 3 finding 3) |
| A2 (fuzzy read)       | rc | rc | OK |
| A3 (phantom)          | rc | rc | OK |
| A5A (read skew)       | rc | rc | OK |
| A5B (write skew)      | si | si | OK |
| P2 (anti-dep phantom) | si | si | OK |
| P3 (phantom inverse / DELETE) | rc | rc | OK |

The G1c discrepancy is **already documented as a design choice** in
RED_TEAM_E13_ROUND3 finding 3: E13 follows the read-time interpretation
("every observed read corresponds to some committed writer") rather
than Adya's PL-2 G1 cycle prohibition. Both interpretations are
defensible. Closed-predicate also rejects G1c at every level via graph
analysis. This is a definitional difference, not a checker bug.

All other 8 canonicals match expected. Round 6 introduces no new
Hermitage-canonical issues.

### Finding 5: Hand-crafted chain probes (14 cases).

`_round6_chain_probe.py` covers shapes round 1-5 didn't hit:

- 4-tx INSERT-DELETE-INSERT-READ chain
- predicate-on-key with DELETE
- value=0 boundary (write 0 then read 0; write 0 then NULL)
- aborted-tx predicate read (consistent + inconsistent variants)
- same-tx INSERT-DELETE-INSERT-READ
- same-tx WRITE-DELETE-WRITE-READ (NULL and value variants)
- predicate-on-key range and in_set

Pre-fix: 13/14 OK; **P6b same-tx WRITE-DELETE-WRITE-READ=2 failed**
(E13 said `read-committed`, expected `(none)` — the trigger for finding 2).

Post-fix: 14/14 OK. Aborted-tx pred-reads correctly ignored. value=0
boundary correctly handled.

## Bottom line

**WEAKENS_THEN_STRENGTHENS_AGAIN_AGAIN.**

Round 6 found **two new substantive soundness bugs**:

- Finding 1: DELETE_SENTINEL=-1 collided with legitimate user value -1.
- Finding 2: cross-tx parallel of round-5's WRITE-after-DELETE no-op.

Both fixes applied in working tree:

```
src/jepsen_smt/inference.py
  + DELETE_SENTINEL = "__DELETED__"   (was -1; finding 1)
  + new _tx_effective_state helper    (finding 2)
  ~ rewrote _writers_of_key           (finding 2)
  ~ rewrote _writers_of_key_value     (finding 2)
```

After applying both fixes:

- Boundary corpus: 33/33 unchanged.
- Diverse corpus (120 cases): 2 documented disagreements unchanged.
- Chain probes (14 cases): 14/14.
- Hermitage canonicals: 8/9 (G1c is a documented design choice).
- value=-1 probe (5/5 corrected; before-fix 0/5).
- cross-tx PG-state probe (4/4 corrected; before-fix 1/4).
- Round 6 fuzzer at seeds 7777/8888/9999: 0 cases where E13 weaker
  than Elle (after both fixes); the 6 cases where E13 disagrees with
  rw-register on seed 8888 are all E13 correctly catching phantoms
  and lost-row anomalies that rw-register is structurally blind to.
- Cumulative load-bearing audit: all 5 prior fixes still load-bearing.

Round 6 was **NOT a clean convergence**. The convergence-confirmed
report cannot be written; round 6 found real bugs and fixed them.
A round 7 would be advisable to confirm no further regression.

For all headline claims:

- **Claim 1** (boundary 33/33): SUPPORTS, unchanged with round-6 fixes.
- **Claim 2** (diverse 120, 2 disagreements): SUPPORTS, unchanged.
- **Claim 3** (E13 ≥ cp): SUPPORTS post-round-6-fixes. The intra-tx
  WRITE-after-DELETE divergence documented in round 5 finding 3 now
  also applies cross-tx (same model-divergence; cp follows abstract
  WRITE, E13 follows PG UPDATE semantics).
- **Claim 4** (E13 only oracle for predicates outside cp): unchanged.
- **Claim 5** (lost-row anomaly): SUPPORTS; round-6 cross-tx fix
  resolves a previously-undocumented E13 false-positive on the
  WRITE-after-DELETE-by-other-tx variant of the same pattern.
- **Claim 6** (E13 strictly stronger on malformed obs / pred-anomalies):
  STRENGTHENED — finding 1's fix removes a class of false-positive
  rejections; finding 2's fix removes a class of false-negative accepts.
- **Claim 7** (empty in_set, zero-width range, singleton in_set): unchanged.

## Recommended actions

**Finding 1 (high priority, single-line fix).** Land the patch:

```
src/jepsen_smt/inference.py:50
  -DELETE_SENTINEL = -1
  +DELETE_SENTINEL = "__DELETED__"
```

Recommended commit message:

```
Fix DELETE_SENTINEL collision with int value -1 (round 6)

Pre-fix, DELETE_SENTINEL was the int -1, which collided with legitimate
user WRITEs of value -1 — a real PG INT column accepts -1. The encoder
treated `Op.w(k, -1)` as if the tx had performed a DELETE, causing
both false-positive rejections (legitimate r(k)=-1 → "DELETE_SENTINEL
leak") and false-negative acceptances (NULL read after w(k,-1) →
falsely accepted as delete-driven absence).

Change DELETE_SENTINEL to a distinct string "__DELETED__" that cannot
equal any int the user might write. All == / != comparisons continue
to work via Python's cross-type equality (int == str returns False).

Per RED_TEAM_E13_ROUND6 finding 1.
```

**Finding 2 (high priority, ~30-line fix).** Land the patch:

```
src/jepsen_smt/inference.py
  + def _tx_effective_state(...)              (new helper, ~22 lines)
  ~ def _writers_of_key_value(...)            (rewritten, simpler)
  ~ def _writers_of_key(...)                  (rewritten, simpler)
```

Recommended commit message:

```
Apply PG row-state semantics cross-tx in writers helpers (round 6)

Round 5 fixed _own_preceding_write (intra-tx) to apply PG WRITE-on-
absent-row no-op semantics. But _writers_of_key and _writers_of_key_value
(used for cross-tx read justification by RC/SI/SER/strict-SER paths)
still picked the latest WRITE value op-by-op, so a tx
[w(k, x), delete(k), w(k, y)] was treated as a cross-tx writer of
value y (instead of effective DELETE).

Failure modes: (a) E13 accepted impossible cross-tx reads of y after
the chain (false-negative), (b) E13 rejected legitimate cross-tx
NULL reads with "no committed tx deletes it" (false-positive).

Add _tx_effective_state helper and route both writers helpers through
it. Same row-state machine as round 5's _own_preceding_write fix.

Per RED_TEAM_E13_ROUND6 finding 2.
```

**Finding 3 (no action).** All 5 prior fixes verified load-bearing.

**Finding 4 (no action).** Hermitage canonicals as expected; G1c
disposition is documented design choice from round 3.

**Finding 5 (no action).** Chain probes mostly served as discovery
vehicle for finding 2; both findings now resolve all 14 cases.

## Convergence claim, restated honestly (round 6)

"After rounds 1-6 of red-team review, with all seven fixes applied
(rounds 1-5 as documented + round 6 finding 1: DELETE_SENTINEL
sentinel-value collision; round 6 finding 2: cross-tx WRITE-after-
DELETE no-op), **E13 is at least as strong as Elle's rw-register and
closed-predicate checkers on every case examined across rounds 1-6:
33 boundary cases, 120 diverse-corpus cases, 30 phantom-corpus cases,
~3500 fuzzer cases (rounds 4-6), 9 Hermitage canonicals, 14 round-6
chain probes, 5 value=-1 probes, 4 cross-tx PG-state probes.**

The single documented model-divergence (intra-tx and now cross-tx
WRITE-after-DELETE: E13 follows PG-UPDATE semantics, cp follows Adya
abstract-WRITE) remains. This is a model-choice divergence, not a
checker-strength issue.

Round 6 found two new substantive bugs and fixed both. **A round 7
is recommended** to confirm no further regression — round 6 should
not be the terminal round given that two new soundness gaps were
discovered."

---

**Working tree state at end of round-6:**

- `src/jepsen_smt/inference.py`: ~52 lines changed across DELETE_SENTINEL
  declaration, _writers_of_key_value, _writers_of_key, and new
  _tx_effective_state helper. Uncommitted but load-bearing — should
  be landed as two commits (one per finding).
- `RED_TEAM_E13_ROUND6.md` (this file): created.
- `scripts/_round6_fuzzer.py`,
  `scripts/_round6_chain_probe.py`,
  `scripts/_round6_hermitage.py`,
  `scripts/_round6_loadbearing.py`,
  `scripts/_round6_neg_value_fuzz.py`,
  `scripts/_round6_value_minus_one.py`,
  `scripts/_round6_writers_helper_bug.py`,
  `scripts/_round6_writers_helper_pred.py`: created during the
  session, deleted at end of session per the round-3+ convention.
  Outputs in `/tmp/round6_*` are session artifacts.
