# Red-Team Review: INSERT/DELETE Additions to E13

**Reviewer:** hostile-mode session
**Date:** 2026-04-23
**Scope:** OpKind.INSERT / OpKind.DELETE additions, DELETE_SENTINEL=-1
encoding choice, elle-bridge passthrough, boundary-corpus regression.

## Conclusions to attack

1. INSERT correctly handled by E13; agrees with closed-predicate.
2. DELETE correctly handled via DELETE_SENTINEL=-1; agrees with closed-predicate.
3. DELETE_SENTINEL=-1 won't collide because generators emit positive only.
4. Boundary corpus 12/12 textbook-correct after additions.

## Verdicts

| Conclusion | Verdict |
|---|---|
| (1) INSERT correctly handled | **OVERTURNS_CONCLUSION** — point-read paths in `check_si` and `check_strict_ser` ignore `OpKind.INSERT` entirely. SI WW-conflict prevention also ignores INSERT. |
| (2) DELETE correctly handled | **WEAKENS_CONCLUSION** — adversarial observations exposing the sentinel (e.g. `pred(eq, v, -1)` returning a deleted row) are accepted as valid. Point-read of -1 is misclassified by SI/strict-SER paths regardless of whether the source is a real WRITE-of-(-1) or a DELETE. |
| (3) Sentinel won't collide because generators only emit positive | **WEAKENS_CONCLUSION** — true today by construction, but the soundness argument is one generator-bug or one externally-supplied fixture away from breaking. The encoding has no defensive check. |
| (4) Boundary corpus 12/12 | **WEAKENS_CONCLUSION** — true but vacuous. The 12 fixtures contain *zero* INSERT or DELETE ops, so the regression check did not exercise the new code path at all. |

Aggregate stance: **OVERTURNS_CONCLUSION** for the headline claim that
INSERT is correctly encoded.

---

## Methodology

- All mutations backed up to `/tmp/INSDEL_redteam_inference.py.bak`.
- Probes: `/tmp/insdel_probe.py`, `/tmp/insdel_probe2.py`,
  `/tmp/insdel_probe3.py`, `/tmp/insdel_pg_probe.py`.
- Real PostgreSQL SUT used for end-to-end validation
  (`jepsen_smt_redteam`).
- Final `git diff` against backup is empty for the mutations I made; the
  remaining diff is project-internal in-session edits the user said were
  intentional (added `_inserters_of_key`, `_is_initially_populated`,
  unborn-key option in predicate-read branches).
- Final boundary corpus run: 12/12 OK (matches pre-attack baseline).

---

## Finding 1 (CRITICAL): SI/strict-SER point-read paths ignore INSERT

**Where:** `inference.py` lines ~344-353 (`check_si`) and ~532-539
(`check_strict_ser`).

```python
for w_op in sk.transactions[w_tid].ops:
    if w_op.kind == OpKind.WRITE and w_op.key == op.key:
        writers_of_key.append((w_tid, w_op.value))
        break
```

This local writer-enumeration considers **only `OpKind.WRITE`**, not
`OpKind.INSERT`. Result: a point read of an inserted value cannot be
explained at SI or strict-SER, so they reject as "no committed writer
of that value" even when an INSERT clearly exists.

`check_ser` is correct (uses the helper `_writers_of_key`); `check_rc`
is correct (uses helper `_writers_of_key_value`). The disagreement is
internal — helpers respect INSERT, but `check_si`/`check_strict_ser`
inline a hand-rolled writer enumeration that does not.

**Demonstration (synthetic, no SUT):**

```
Skeleton: T0[insert(0, 100)]; T1[r(0)]
Observation: reads[(1,0)] = 100
E13 verdict:
  RC:        (True, '')
  SI:        (False, 'no committed writer of that value (SI)')
  SER:       (True, '')
  StrictSER: (False, 'no committed writer (strict-SER)')
  classify -> serializable
```

`check_ser` correctly explains it; `check_si` and `check_strict_ser`
both reject. So a tx that simply does `insert(0,100)` and another that
reads `100` is downgraded from strict-serializable to serializable.

**End-to-end validation against PostgreSQL SERIALIZABLE:**

```
Skeleton: T0[insert(0, 42)]; T1[r(0)]
Schedule: T0 begin/op/commit, then T1 begin/op/commit (sequential).
Observation from Postgres SERIALIZABLE: reads[(1,0)] = 42, no aborts.
E13 classify -> serializable    (CORRECT: strict-serializable)
```

A real, perfectly strict-serializable PostgreSQL run is
mis-classified by E13 as merely serializable. **Not "weaker but still
sound" — strictly false-negative on the strongest model.**

**Boundary-corpus blind spot:** Mutating `_op_writes_key` to drop
INSERT (i.e. break the helpers entirely) leaves the boundary-corpus
verdict unchanged at 12/12 OK. The corpus does not exercise INSERT.

---

## Finding 2 (CRITICAL): SI WW-conflict prevention ignores INSERT/DELETE

**Where:** `inference.py` lines ~215-217 (`check_si`); same code in
`model.py` `SIEncoding.build` lines ~289-291.

```python
shared = (
    {o.key for o in sk.transactions[i].ops if o.kind == OpKind.WRITE}
    & {o.key for o in sk.transactions[k].ops if o.kind == OpKind.WRITE}
)
```

Two concurrent committed txs that both INSERT the same key (or both
DELETE) escape WW-conflict prevention. The synthesized history I
fed in (b-double-insert) was accepted as serializable; a real
PostgreSQL run rejects (one tx aborts on duplicate key). E13's
encoding admits histories that no SQL SUT would ever produce.

This is unsoundness in the direction of "accepts impossible histories"
rather than the more familiar "rejects possible ones," but it
matters for any campaign that uses E13 to *generate* skeletons
expected to be SI-legal — those skeletons may not be realizable.

---

## Finding 3 (HIGH): DELETE_SENTINEL leak via point read

If an observation supplies `(tid, op_idx) -> -1` for a point read of a
key whose only writer is a `DELETE`, RC accepts it (because RC's
helper-based writer-enumeration treats DELETE as "writer of -1").
SI and strict-SER reject — but for the *wrong* reason (they would
reject any value-of-(-1) read regardless of whether a delete exists,
per Finding 1). So the verdict happens to be "serializable", which
hides the encoding bug.

This is fragile: the moment one of the SI/strict-SER paths is
"fixed" to consider DELETE as a writer of -1 (consistent with
helpers), the bug becomes visible — the encoding will say
strict-serializable for a point read that should be impossible
(deleted rows shouldn't be readable as -1; real DBs return NULL).

**Concrete probe (A2):**
```
T0[r(0)], T1[delete(0)], reads[(0,0)] = -1
E13 -> serializable    (RC says yes, SI/strict-SER reject for wrong reason)
```

---

## Finding 4 (HIGH): DELETE_SENTINEL leak via predicate read

If an observation supplies `pred(eq, v, -1) -> [(0, -1)]` for a tx
that ran while another tx deleted key 0, E13 says **serializable**
(SI: True, RC: True). In real DB semantics, a deleted row cannot
appear in any predicate's result set — period. The sentinel is leaked
into the predicate result-set search.

**Concrete probe (h):**
```
T0[pr(eq,v,-1)], T1[delete(0)], pred_reads[(0,0)] = [(0,-1)]
E13 -> serializable
```

This means an attacker (or a malformed harness) feeding back a
synthesized observation with `(0,-1)` rows can mask a delete-driven
inconsistency as "serializable". Not exploitable in the current
harness (which can't return -1 for a deleted row from a real SUT)
but the encoding has no soundness check rejecting such observations.

---

## Finding 5 (HIGH): Aborted-insert dirty-read CORRECTLY rejected

Probe (j-bad): T0 sees `[(0,100)]` from T1 which inserted+aborted.
E13 returns `None` for strongest-consistency — all four models
reject. **GOOD.** The aborted-tx exclusion in helpers carries
through correctly to predicate-read constraints.

This was the only attack the encoding fully handled cleanly.

---

## Finding 6 (MEDIUM): Disagreement with closed-predicate on
delete-then-insert and other combined ops

The `cp-mops-for-tx` Clojure passes `:insert` and `:delete` straight
through to closed-predicate. E13 and closed-predicate routinely
disagree on combined-op cases:

| case | E13 | closed-predicate |
|---|---|---|
| b-double-insert | serializable | strict-serializable |
| c-delete-then-insert | serializable | read-committed |
| d-delete-never-existed | strict-serializable | serializable |

These are not just "different verdicts on the same observation" —
they are *substantial* verdict gaps that contradict the project's
"closed-predicate agrees with E13" empirical claim. The disagreement
stems from each tool having different views of insert/delete
semantics (closed-predicate models the lifecycle: unborn -> alive
-> dead; E13 collapses delete to "wrote -1").

The task brief says "closed-predicate agrees" — for INSERT/DELETE
combined cases it does NOT agree.

---

## Finding 7 (LOW/MEDIUM): JSON faithfulness — predicate-read result
sets correct

Inspecting JSON for `c-delete-then-insert` and `e-RYOW-through-insert`
shows the bridge correctly emits `kind: "delete"` and `kind: "insert"`
plus the `predicate_reads` map. The init op is generated with all
keys at 0 — but for a key that's first INSERTed, init=0 may be wrong
(closed-predicate may want unborn). Per the project's added
`_is_initially_populated` helper there is awareness of this issue
in E13 but the bridge's `build-cp-history` always emits init=0
for all keys (`(into {} (for [k (range n-keys)] [(key->elle k) 0]))`).

This is consistent with what I see in disagreement (3) above —
closed-predicate sees a "key already exists with value 0" for a key
the harness intended to be unborn, so an insert against that key may
be treated by closed-predicate as a write rather than a fresh insert.
This is a faithfulness gap in the bridge, not the encoding itself.

---

## Mutations performed (all restored)

1. `DELETE_SENTINEL = -1` -> `-999999`. Re-ran probes; verdicts
   identical for all attack cases (since attacks don't produce
   -999999 observations). Restored.
2. `_op_writes_key`: removed INSERT clause. Boundary corpus still
   12/12 OK — confirming the corpus does not exercise INSERT
   semantics. Restored.

`git diff` against `/tmp/INSDEL_redteam_inference.py.bak` shows only
the project's intentional in-session additions (`_inserters_of_key`,
`_is_initially_populated`, predicate-read branches enriched with
unborn-key option). My probe mutations are all gone.

Final boundary-corpus run: 12/12 textbook-correct.

---

## Recommendations (out of scope for the red team but trivially fixable)

1. Replace inline `OpKind.WRITE`-only writer enumeration in `check_si`
   point-read branches (lines ~344-353) and `check_strict_ser`
   (lines ~532-539) with calls to `_writers_of_key`. Same in `check_si`
   v=0 branch (lines ~317-323). Without this fix, conclusion (1) is
   false.
2. Update WW-conflict checks in `check_si` and `model.py
   SIEncoding.build` to include INSERT and DELETE.
3. Add at least three INSERT cases and three DELETE cases to the
   boundary corpus before claiming "12/12 textbook-correct" implies
   anything about INSERT/DELETE.
4. Consider whether DELETE_SENTINEL=-1 leaks via predicate matching:
   either (a) reject predicates whose value equals DELETE_SENTINEL,
   (b) move to a non-numeric sentinel and have the encoding
   distinguish "exists with value v" from "deleted" structurally,
   (c) pick a sentinel outside any conceivable user range
   (e.g. `MIN_INT`) — but recognize this is still a leak waiting
   to happen.
5. Reconcile E13 vs closed-predicate on insert/delete lifecycle:
   the bridge's init=0-for-all-keys assumption is the most likely
   source of the disagreements in (b), (c), (d) above.

---

## Appendix: full probe outputs

See `/tmp/insdel_probe_out.txt` (saved during run) and:
- `/tmp/insdel_probe.py` — attacks (a)-(j) and JSON faithfulness
- `/tmp/insdel_probe2.py` — sentinel-collision deep dives
- `/tmp/insdel_probe3.py` — slam-dunk demonstration of Finding 1
- `/tmp/insdel_pg_probe.py` — end-to-end PostgreSQL validation
