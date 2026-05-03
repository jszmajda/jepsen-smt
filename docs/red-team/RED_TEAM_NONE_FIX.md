# Red-team review of None / lost-row fix

## Methodology

Backed up `src/jepsen_smt/inference.py` to `/tmp/inference.py.bak`. Mutated
the file in-place, ran `scripts/e13_boundary_map.py` (and targeted Python
probes) to observe the impact on:
- the lost-row case (case 20, expected `(none)`),
- legit-absent cases (DELETE-then-NULL cross-tx, unborn-key NULL read),
- pre-existing 19 cases (must remain unchanged).

After each mutation, restored from backup and verified with `diff` / final
boundary run that headline numbers (21/22 OK, lost-row OK, lost-row only
DIFF on the documented `value-phantom (all)` cp disagreement) match the
pre-attack baseline. Final `diff /tmp/inference.py.bak` confirms the file
matches the backup.

I also probed the patch with hand-built adversarial observations
(`/tmp/red_team_adversarial.py`, `/tmp/red_team_off_by_one.py`,
`/tmp/red_team_pred_lostrow.py`, `/tmp/red_team_pg_lostrow.py`) — including
an end-to-end test that runs a sound Postgres workload on
`jepsen_smt_redteam` and confirms E13 rejects a forged lost-row.

Time spent: ~40 min.

## Mutations attempted

### Mutation 1: revert RC None handler

- What I changed: replaced the four-clause `if v is None:` block in
  `check_rc` (lines 167–188) with `continue`.
- Hypothesis if real: lost-row case will leak as `read-committed`.
- Hypothesis if artifactual: classification stays `(none)` (some other check
  catches it).
- What actually happened: lost-row case classified as `read-committed`
  (DIFF). Other 21 cases unchanged.
- Verdict: SUPPORTS_CONCLUSION.
- Note: RC fix is load-bearing.

### Mutation 2: revert SI None handler

- What I changed: replaced the SI `if v is None:` block (lines 382–416)
  with `continue`.
- What actually happened: lost-row case classified as `snapshot-isolation`
  (DIFF). Other 21 cases unchanged.
- Verdict: SUPPORTS_CONCLUSION.
- Note: SI encoding is load-bearing.

### Mutation 3: revert SER None handler

- What I changed: replaced the SER `if v is None:` block (lines 493–524)
  with `continue`.
- What actually happened: lost-row case classified as `serializable`
  (DIFF). Other 21 cases unchanged.
- Verdict: SUPPORTS_CONCLUSION.
- Note: SER encoding is load-bearing.

### Mutation 4: revert strict-SER None handler

- What I changed: replaced the strict-SER `if v is None:` block (lines
  674–703) with `continue`.
- What actually happened: lost-row case classified as `strict-serializable`
  (DIFF) — i.e. the original silent-accept gap. Other 21 cases unchanged.
- Verdict: SUPPORTS_CONCLUSION.
- Note: strict-SER fix is the most damaging when reverted, exactly
  matching the pre-fix behavior.

### Mutation 5: vacuity check — `check_strict_ser` → always-LEGAL

- What I changed: at the top of `check_strict_ser`, returned `True, ""`
  unconditionally.
- What actually happened: lost-row case classified as `strict-serializable`
  (DIFF), plus two pre-existing cases that should be RC bumped up to
  `s-ser`. Demonstrates the strict-SER check is non-vacuous.
- Verdict: SUPPORTS_CONCLUSION.

### Mutation 6: helper `_is_initially_populated` → always False

- What I changed: replaced the body with `return False`, so every key
  is treated as "unborn".
- Hypothesis if real: lost-row case escapes via the unborn branch
  (which fires unconditionally with empty inserter list → `BoolVal(True)`).
- What actually happened: lost-row case classified as `strict-serializable`
  (DIFF). Several other cases also broke. Confirms `_is_initially_populated`
  is the gate that distinguishes lost-row from legit-unborn-NULL.
- Verdict: SUPPORTS_CONCLUSION.
- Note: this helper is the single point on which the lost-row distinction
  hinges.

### Adversarial scenario A: INSERT → DELETE → INSERT → NULL-read (real-time forced last)

- Skeleton: T0 inserts (0,1); T1 deletes (0); T2 inserts (0,5); T3 reads
  key 0 = NULL. Real-time T0 < T1 < T2 < T3.
- What actually happened: classified as `serializable`, strict-SER
  rejects (real-time forces T3 last, after T2's INSERT). At pure SER, Z3
  finds an order T0,T1,T3,T2 where T3 sees DELETE most-recent.
- Verdict: SUPPORTS_CONCLUSION.
- Note: encoding correctly distinguishes ser-acceptable reorderings from
  strict-SER's real-time floor.

### Adversarial scenario B: concurrent DELETEs of same key

- Skeleton: T0 writes (0,100); T1 and T2 both DELETE key 0 concurrently;
  T3 reads NULL. Real-time T0 < {T1,T2} < T3.
- What actually happened: classified as `strict-serializable`. Multiple
  DELETEs don't confuse the encoding; at least one valid ordering exists
  with a DELETE most-recent.
- Verdict: SUPPORTS_CONCLUSION.

### Adversarial scenario C: own-INSERT-then-NULL-read (RYOW violation)

- Skeleton: T0 inserts (5,99) then reads key 5 = NULL. Should be impossible.
- What actually happened: classified as `(none)` (rejected at all four
  levels). RYOW branch correctly catches own_v != DELETE_SENTINEL.
- Verdict: SUPPORTS_CONCLUSION.

### Adversarial scenario D: WRITE → DELETE → WRITE → NULL-read (real-time forbid)

- Skeleton: T0 writes (0,10); T1 deletes (0); T2 writes (0,20); T3 reads
  key 0 = NULL. T0 < T1 < T2 < T3 in real-time.
- What actually happened: `serializable` (Z3 reorders), strict-SER
  rejects. Same shape as scenario A.
- Verdict: SUPPORTS_CONCLUSION.

### Adversarial scenario E: single-tx NULL read on never-touched key

- Skeleton: T0 reads key 0 = NULL. Key initially populated, no DELETE,
  no INSERT, no other tx.
- What actually happened: classified as `(none)`. Off-by-one boundary
  handled correctly.
- Verdict: SUPPORTS_CONCLUSION.

### Adversarial scenario F: own DELETE → NULL read (RYOW legit)

- Skeleton: T0 deletes 0, then reads NULL.
- What actually happened: classified as `strict-serializable`.
- Verdict: SUPPORTS_CONCLUSION.

### Adversarial scenario G: unborn key with multiple INSERTers, T0 reads first

- Skeleton: T0 reads (5)=NULL; T1, T2 insert (5,99), (5,98). T0 < T1 < T2.
- What actually happened: classified as `strict-serializable`.
- Verdict: SUPPORTS_CONCLUSION.

### Adversarial scenario H: NULL read on completely never-touched key

- Skeleton: 1 tx, 1 NULL read on key 99 (n_keys=100). No INSERT or DELETE
  of any kind.
- What actually happened: classified as `(none)`. The unborn branch does
  NOT fire because `_is_initially_populated` returns True (no INSERT op
  for key 99). Off-by-one safe.
- Verdict: SUPPORTS_CONCLUSION.

### Adversarial scenario I: aborted INSERTer + NULL read

- Skeleton: T0 inserts (7,42), aborts; T1 reads NULL.
- What actually happened: classified as `strict-serializable`. Aborted
  inserters are filtered out of `_inserters_of_key`, so the unborn cond
  list is empty (`BoolVal(True)`), accepted. This is correct: an aborted
  INSERT means key 7 was never born.
- Verdict: SUPPORTS_CONCLUSION.

### Adversarial scenario J: aborted-INSERT + committed-WRITE + NULL-read

- Skeleton: T0 INSERT(7,42) aborts; T1 WRITE(7,5) commits; T2 reads NULL.
- What actually happened: classified as `strict-serializable`.
- Note: this is a marginal edge — T1 issuing a WRITE without INSERT to
  an "unborn" key is itself a SUT-level malformed scenario (most real
  DBs reject `UPDATE ... WHERE k=…` against a non-existent row by
  returning 0 rows affected, but that's a SUT contract issue, not a
  read-anomaly). The patch's encoding accepts it because:
  (a) `_is_initially_populated(sk, 7)` returns False (T0 has an INSERT
  op even though aborted),
  (b) the unborn branch's inserter list is empty (T0 filtered as aborted),
  so the unborn cond is `BoolVal(True)` and trivially succeeds.
- Verdict: WEAKENS_CONCLUSION (mild — out-of-scope but worth noting).
- Recommendation: either treat WRITEs to never-INSERTed keys as a
  separate input-validation failure, or refine the unborn branch to
  also check that no committed writer of `key` has commit_pos <
  reader's position. Not a blocker for the current patch's claim,
  which is about classical lost-row.

### Adversarial scenario PRED: predicate-read analog of lost-row

- Skeleton: T0 writes (0,100), commits; T1 predicate-reads `eq,v,100`
  and gets `[]` (the row is silently missing).
- What actually happened: classified as `serializable`. Only strict-SER
  rejects (via real-time order). Pred-`all` variant ends up as
  `read-committed` (RC accepts it but SI/SER/strict-SER reject).
- Verdict: WEAKENS_CONCLUSION.
- Note: the patch only covers point-read NULL. Predicate-read missing-row
  is a structurally identical anomaly that the patch did not target. The
  pre-existing "k not in observed_by_key" branch in the predicate-read
  encoder uses different logic (matches against initial 0 / writer
  values), and it does not enforce that committed inserter/writer must
  not commit before the snapshot for an initially-populated key. The
  headline claim "lost-row anomalies are now correctly classified as
  None" is true only for **point-read** lost rows, not for predicate-read
  variants. This is a pre-existing gap, not regression — but limits how
  broadly the claim should be stated.

### End-to-end Postgres test

- Procedure: connect to `jepsen_smt_redteam`, create table, run T0:
  UPDATE k=0 SET v=100; T1: SELECT v WHERE k=0. Confirm Postgres returns
  100 (sound). Then build a forged Observation pretending T1 read NULL
  and pass it through E13.
- What actually happened: real Postgres returned 100 (sound). Forged
  lost-row Observation was rejected by E13 at all four levels with
  consistent error messages.
- Verdict: SUPPORTS_CONCLUSION.

## Bottom line

**Survives** for the headline claim — narrowly stated (point-read lost-row).

- Each of the four `check_*` None handlers is independently load-bearing;
  reverting any one of them lets the lost-row case sneak in at that level.
- The helper `_is_initially_populated` is the single gate distinguishing
  legit-unborn from lost-row; mutating it breaks the fix.
- Strict-SER is non-vacuous (always-LEGAL mutation breaks the lost-row
  case and several others).
- All 21 pre-existing OK cases are unchanged; the documented `value-phantom
  (all)` cp DIFF is the only baseline DIFF and is unrelated to the patch.
- Adversarial cases A, B, C, D, E, F, G, H, I, K, L all classify correctly.
- End-to-end: Postgres workload sound; E13 rejects a forged lost-row.

**Weakened** on two narrow framings:

1. The patch does NOT cover the predicate-read analog of lost-row
   (predicate result silently missing a row that was just committed).
   Pred-`eq` cases sneak through at SER (only strict-SER rejects via
   real-time); pred-`all` slides down to RC.
2. Scenario J (aborted INSERTer + committed WRITE on the unborn-marked
   key + NULL read) is accepted as strict-serializable due to the unborn
   branch's empty-inserter trivial truth. This is a malformed-SUT edge
   case, not a classical lost-row, but the unborn branch could be
   tightened to also rule out committed writers of the key (other than
   DELETE) with commit_pos before the reader.

## Recommended honest restatement

> The fix closes the point-read lost-row gap: a committed `WRITE` of a
> key followed by a `NULL` point-read of that key is now rejected at all
> four checked levels (RC, SI, SER, strict-SER), provided the key is
> initially populated and no committed `DELETE` precedes the read. Each
> of the four `check_*` handlers is independently load-bearing. Legitimate
> NULL reads (own-DELETE RYOW, cross-tx after committed DELETE, unborn
> keys with no committed INSERTer-before-reader) remain accepted at
> strict-serializable. The fix does not introduce regressions in the
> pre-existing 19 boundary cases.
>
> Out of scope (not addressed by this patch): predicate-read missing-row
> anomalies; WRITEs to never-INSERTed keys followed by NULL-reads of those
> keys.

## Specific code changes that would address findings

1. Extend the absent-key encoding to predicate-read missing rows: when
   `k not in observed_by_key`, an initially-populated key with no
   committed DELETE and at least one committed writer with a matching
   value should force the writer to commit after the reader's snapshot —
   the same shape the point-read `if v is None` block uses. Currently
   the predicate path encodes "visible value at snapshot doesn't match
   predicate" but does not encode the absent-row analog of lost-row at
   SER (only strict-SER catches it via real-time).

2. Tighten the unborn branch: when a key has at least one INSERT op
   (so `_is_initially_populated` returns False), but all INSERT ops are
   in aborted txs while at least one committed tx WRITES the key, treat
   that as a malformed observation (or at minimum require no committed
   non-DELETE writer of that key to commit before the reader's
   snapshot). This addresses scenario J.

3. Add scenarios A and D (real-time-forbids-via-INSERT-after) to the
   boundary corpus to lock in the strict-SER vs SER distinction the
   encoding correctly enforces.

4. Add a predicate-read lost-row case (pred-eq variant) to the boundary
   corpus so any future regression in the pred encoder surfaces.
