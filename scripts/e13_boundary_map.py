"""E13 boundary mapping: 10+ small synthesized cases probing where E13
and the two Elle checkers (rw-register + closed-predicate) agree and
diverge. Each case is hand-built so we know the textbook answer.

The matrix tells us:
- Where all three agree (the easy cases)
- Where E13 alone gives a verdict (untranslatable predicates)
- Where E13 + closed-predicate agree but rw-register doesn't
- Where E13 disagrees with closed-predicate (the boundary)
"""
from __future__ import annotations
import sys
from dataclasses import dataclass

from jepsen_smt.model import Op, Skeleton, Transaction
from jepsen_smt.harness import Observation
from jepsen_smt.elle_bridge import classify_batch as elle_batch
from jepsen_smt.inference import classify as e13_classify


@dataclass
class Case:
    name: str
    expected: str  # textbook strongest consistent model
    skeleton: Skeleton
    observation: Observation


def make_obs(sk: Skeleton, *, point_reads=None, pred_reads=None,
             aborted=None, start_ns=None, commit_ns=None,
             final_state=None) -> Observation:
    obs = Observation(skeleton=sk, sut="boundary")
    n = sk.n_txns
    obs.aborted = dict(aborted or {tid: False for tid in range(n)})
    if point_reads:
        for k, v in point_reads.items():
            obs.reads[k] = v
    if pred_reads:
        for k, rows in pred_reads.items():
            obs.predicate_reads[k] = rows
    obs.start_ns = dict(start_ns or {tid: tid * 2 for tid in range(n)})
    obs.commit_ns = dict(commit_ns or {tid: tid * 2 + 1 for tid in range(n)})
    if final_state:
        obs.final_state = dict(final_state)
    return obs


def case(name: str, expected: str, sk: Skeleton, **kw) -> Case:
    return Case(name=name, expected=expected,
                skeleton=sk, observation=make_obs(sk, **kw))


# ------- Cases -------

CASES: list[Case] = []

# 1. Membership-change phantom under (eq,v,0): key 0 leaves match set
sk = Skeleton([
    Transaction(0, [Op.pr(('eq','v',0)), Op.pr(('eq','v',0))]),
    Transaction(1, [Op.w(0, 100)]),
], n_keys=2)
CASES.append(case("membership-phantom (eq)", "read-committed", sk,
                  pred_reads={(0,0):[(0,0),(1,0)], (0,1):[(1,0)]}))

# 2. Value-change phantom under (all,): key 0 value changes 0->100
sk = Skeleton([
    Transaction(0, [Op.pr(('all',)), Op.pr(('all',))]),
    Transaction(1, [Op.w(0, 100)]),
], n_keys=2)
CASES.append(case("value-phantom (all)", "read-committed", sk,
                  pred_reads={(0,0):[(0,0),(1,0)], (0,1):[(0,100),(1,0)]}))

# 3. Untranslatable: phantom under (neq,v,0)
sk = Skeleton([
    Transaction(0, [Op.pr(('neq','v',0)), Op.pr(('neq','v',0))]),
    Transaction(1, [Op.w(0, 100)]),
], n_keys=1)
CASES.append(case("phantom (neq)", "read-committed", sk,
                  pred_reads={(0,0):[], (0,1):[(0,100)]}))

# 4. Read-your-own-writes: tx writes then predicate-reads, sees own write
sk = Skeleton([
    Transaction(0, [Op.w(0, 100), Op.pr(('neq','v',0))]),
], n_keys=1)
CASES.append(case("RYOW predicate", "strict-serializable", sk,
                  pred_reads={(0,1):[(0,100)]}, final_state={0:100}))

# 5. Read-only: tx does only predicate reads, no writes
sk = Skeleton([
    Transaction(0, [Op.pr(('all',))]),
    Transaction(1, [Op.pr(('all',))]),
], n_keys=2)
CASES.append(case("read-only predicates", "strict-serializable", sk,
                  pred_reads={(0,0):[(0,0),(1,0)], (1,0):[(0,0),(1,0)]}))

# 6. Different predicates, different sets in same tx (LEGAL — not a phantom)
sk = Skeleton([
    Transaction(0, [Op.pr(('eq','v',0)), Op.pr(('eq','v',100))]),
    Transaction(1, []),  # placeholder
], n_keys=2)
sk.transactions[1].ops = [Op.r(0)]
CASES.append(case("different-predicates same-tx", "strict-serializable", sk,
                  pred_reads={(0,0):[(0,0),(1,0)], (0,1):[]},
                  point_reads={(1,0): 0}))

# 7. Phantom with two readers (T0, T2) both seeing change after T1's write
sk = Skeleton([
    Transaction(0, [Op.pr(('eq','v',0)), Op.pr(('eq','v',0))]),
    Transaction(1, [Op.w(0, 100)]),
    Transaction(2, [Op.pr(('eq','v',0)), Op.pr(('eq','v',0))]),
], n_keys=2)
# T0 sees both initial; T1 commits; T2 sees both initial first, then key 0 missing
CASES.append(case("multi-tx phantom (T2 sees change too)", "read-committed", sk,
                  pred_reads={(0,0):[(0,0),(1,0)], (0,1):[(1,0)],
                              (2,0):[(0,0),(1,0)], (2,1):[(1,0)]}))

# 8. Mixed point + predicate consistent within a tx
sk = Skeleton([
    Transaction(0, [Op.r(0), Op.pr(('eq','v',0))]),
    Transaction(1, [Op.w(0, 100)]),
], n_keys=2)
CASES.append(case("mixed point+predicate (consistent)", "strict-serializable", sk,
                  point_reads={(0,0): 0},
                  pred_reads={(0,1):[(0,0),(1,0)]}))

# 9. Mixed point + predicate where T0's point read and predicate read of
#    key 0 disagree on its value. Under SI this is forbidden (single
#    snapshot per tx), but under RC each read sees the state at its time.
sk = Skeleton([
    Transaction(0, [Op.r(0), Op.pr(('eq','v',100))]),
    Transaction(1, [Op.w(0, 100)]),
], n_keys=2)
CASES.append(case("mixed point+predicate (RC-only)", "read-committed", sk,
                  point_reads={(0,0): 0},
                  pred_reads={(0,1):[(0,100)]}))

# 10. Aborted predicate reader (predicate read in aborted tx — should be ignored)
sk = Skeleton([
    Transaction(0, [Op.pr(('all',)), Op.abort()]),
    Transaction(1, [Op.w(0, 100)]),
], n_keys=2)
CASES.append(case("aborted predicate reader", "strict-serializable", sk,
                  pred_reads={(0,0):[(0,0),(1,0)]},
                  aborted={0: True, 1: False}))

# 11. Predicate-only read where everything matches initial
sk = Skeleton([
    Transaction(0, [Op.pr(('lt','v',1000))]),
], n_keys=3)
CASES.append(case("trivially-true range read", "strict-serializable", sk,
                  pred_reads={(0,0):[(0,0),(1,0),(2,0)]}))

# 12. Predicate read returns empty when nothing matches (correct behavior)
sk = Skeleton([
    Transaction(0, [Op.pr(('gt','v',999))]),
], n_keys=3)
CASES.append(case("empty match-set", "strict-serializable", sk,
                  pred_reads={(0,0):[]}))

# 13. INSERT-phantom: T0 reads pred=eq,v,100 returns []; T1 INSERTs (1,100);
#     T0 re-reads, returns [(1, 100)] — RC-only.
sk = Skeleton([
    Transaction(0, [Op.pr(('eq','v',100)), Op.pr(('eq','v',100))]),
    Transaction(1, [Op.insert(1, 100)]),
], n_keys=2)
CASES.append(case("insert-phantom", "read-committed", sk,
                  pred_reads={(0,0):[], (0,1):[(1, 100)]}))

# 14. DELETE-phantom: T0 reads pred=all returns 2 keys; T1 DELETEs key 0;
#     T0 re-reads, returns 1 key — RC-only.
sk = Skeleton([
    Transaction(0, [Op.pr(('all',)), Op.pr(('all',))]),
    Transaction(1, [Op.delete(0)]),
], n_keys=2)
CASES.append(case("delete-phantom", "read-committed", sk,
                  pred_reads={(0,0):[(0, 0), (1, 0)], (0,1):[(1, 0)]}))

# 15. INSERT then RYOW point read in same tx: T0 inserts (3, 42), then
#     reads key 3 = 42. Should be strict-ser.
sk = Skeleton([
    Transaction(0, [Op.insert(3, 42), Op.r(3)]),
], n_keys=4)
CASES.append(case("insert-then-RYOW", "strict-serializable", sk,
                  point_reads={(0, 1): 42}))

# 16. Concurrent INSERTs of same key, both observed reads see initial absence:
#     T0 sees universe = {} (pre-read), inserts (0, 100); T1 sees {} too,
#     inserts (0, 200); both commit. Under SI snapshot, both txs read the
#     pre-insert state, so both think they're inserting fresh — that's
#     classic write-write conflict that SI must abort. Observation as
#     given (both committed) violates SI's WW-conflict rule, so RC at best.
sk = Skeleton([
    Transaction(0, [Op.pr(('all',)), Op.insert(0, 100)]),
    Transaction(1, [Op.pr(('all',)), Op.insert(0, 200)]),
], n_keys=1)
CASES.append(case("concurrent-INSERT both saw empty", "read-committed", sk,
                  pred_reads={(0, 0): [], (1, 0): []},
                  start_ns={0: 0, 1: 1}, commit_ns={0: 3, 1: 2}))

# 17. point-read of an inserted value, cross-tx: T0 inserts (2, 50); T1
#     point-reads key 2 = 50. Sequential. Tests that SI / strict-SER
#     writer-enumeration finds INSERT writers (rec-1 fix).
sk = Skeleton([
    Transaction(0, [Op.insert(2, 50)]),
    Transaction(1, [Op.r(2)]),
], n_keys=3)
CASES.append(case("insert-then-point-read-cross-tx", "strict-serializable", sk,
                  point_reads={(1, 0): 50}))

# 18. delete-then-insert chain, cross-tx: T0 deletes key 0; T1 inserts
#     (0, 99); T2 reads key 0 = 99. Tests writer-enum across DELETE+INSERT.
#     Per H17 fix R3 narrowing (RED_TEAM_H17_FIX_R2): the H17 constraint
#     pairs an inserter with a deleter only when real-time / tx-index
#     orders the inserter BEFORE the deleter, matching cp's positional
#     row-instance model. Here the deleter T0 commits before the inserter
#     T1, so T0's DELETE is a no-op against an unborn row — no constraint.
#     Real-time T0 < T1 < T2 is consistent with strict-SER. cp agrees
#     (verified on cp 0.1.7: strict-SER, no anomalies). The R1 fix
#     wrongly downgraded this to SER; R3 reverts.
sk = Skeleton([
    Transaction(0, [Op.delete(0)]),
    Transaction(1, [Op.insert(0, 99)]),
    Transaction(2, [Op.r(0)]),
], n_keys=1)
CASES.append(case("delete-then-insert-cross-tx", "strict-serializable", sk,
                  point_reads={(2, 0): 99}))

# 19. DELETE removes a key from a predicate result-set, cross-tx: T0
#     writes (0, 100); T1 reads pred=eq,v,100 returns [(0,100)]; T2
#     deletes key 0; T3 re-reads same predicate returns []. Sequential
#     real-time order — strict-serializable.
sk = Skeleton([
    Transaction(0, [Op.w(0, 100)]),
    Transaction(1, [Op.pr(('eq','v',100))]),
    Transaction(2, [Op.delete(0)]),
    Transaction(3, [Op.pr(('eq','v',100))]),
], n_keys=1)
CASES.append(case("delete-removes-from-pred-result", "strict-serializable", sk,
                  pred_reads={(1, 0): [(0, 100)], (3, 0): []},
                  start_ns={0: 0, 1: 2, 2: 4, 3: 6},
                  commit_ns={0: 1, 1: 3, 2: 5, 3: 7}))

# 20. lost-row anomaly: T0 writes (0, 100), commits; T1 starts after T0
#     commits, reads key 0 = NULL. Initially-populated key with no DELETE
#     anywhere — must be rejected as "no consistent model" (per
#     RED_TEAM_INSERT_DELETE_FIX rec 4 fix).
sk = Skeleton([
    Transaction(0, [Op.w(0, 100)]),
    Transaction(1, [Op.r(0)]),
], n_keys=1)
CASES.append(case("lost-row anomaly (NULL read after committed write)",
                  "(none)", sk,
                  point_reads={(1, 0): None},
                  start_ns={0: 0, 1: 2}, commit_ns={0: 1, 1: 3}))

# 21. legit-absent: T0 DELETEs key 0, commits; T1 reads NULL — strict-ser.
sk = Skeleton([
    Transaction(0, [Op.delete(0)]),
    Transaction(1, [Op.r(0)]),
], n_keys=1)
CASES.append(case("DELETE-then-NULL-read-cross-tx", "strict-serializable", sk,
                  point_reads={(1, 0): None},
                  start_ns={0: 0, 1: 2}, commit_ns={0: 1, 1: 3}))

# 22. unborn-key read: T0 reads key 5 = NULL; T1 INSERTs (5, 99).
#     Strict-ser — T0 < T1 in any valid order.
sk = Skeleton([
    Transaction(0, [Op.r(5)]),
    Transaction(1, [Op.insert(5, 99)]),
], n_keys=6)
CASES.append(case("unborn-key NULL read", "strict-serializable", sk,
                  point_reads={(0, 0): None},
                  start_ns={0: 0, 1: 2}, commit_ns={0: 1, 1: 3}))

# 23. INSERT-DELETE-INSERT-NULL with real-time forced last: T0 inserts
#     (0,1); T1 deletes (0); T2 inserts (0,5); T3 reads NULL. With real-
#     time T0<T1<T2<T3, strict-SER must reject (T2's INSERT visible to
#     T3); SER accepts via reorder T0,T1,T3,T2.
sk = Skeleton([
    Transaction(0, [Op.insert(0, 1)]),
    Transaction(1, [Op.delete(0)]),
    Transaction(2, [Op.insert(0, 5)]),
    Transaction(3, [Op.r(0)]),
], n_keys=1)
CASES.append(case("INSERT-DELETE-INSERT-NULL (real-time forces last)",
                  "serializable", sk,
                  point_reads={(3, 0): None},
                  start_ns={0: 0, 1: 2, 2: 4, 3: 6},
                  commit_ns={0: 1, 1: 3, 2: 5, 3: 7}))

# 24. WRITE-DELETE-WRITE-NULL real-time forced: T0 writes (0,10); T1
#     deletes; T2 writes (0,20); T3 reads NULL. Strict-SER rejects, SER
#     accepts via reorder.
sk = Skeleton([
    Transaction(0, [Op.w(0, 10)]),
    Transaction(1, [Op.delete(0)]),
    Transaction(2, [Op.w(0, 20)]),
    Transaction(3, [Op.r(0)]),
], n_keys=1)
CASES.append(case("WRITE-DELETE-WRITE-NULL (real-time forces last)",
                  "strict-serializable", sk,
                  point_reads={(3, 0): None},
                  start_ns={0: 0, 1: 2, 2: 4, 3: 6},
                  commit_ns={0: 1, 1: 3, 2: 5, 3: 7}))
# Case 24 was previously expected="serializable", which reflected the
# pre-PG-row-state-cross-tx-no-op encoder. Brute-force enumeration of
# 4! = 24 commit orders agrees with strict-SER (per
# RED_TEAM_H16_COUNTING_R3.md "Bug A"): under PG row-state semantics,
# T2's WRITE on the absent row (after T1's DELETE) is a no-op in any
# real-time-respecting order, so r(0)=NULL is consistent and there
# exists exactly one strict-ser-respecting permutation.

# 25. predicate-read missing-row with real-time evidence: T0 writes
#     (0,100); T1 pred-reads eq,v,100 returns []. Real-time T0<T1.
#     Strict-SER must reject; SER accepts via reorder T1<T0.
sk = Skeleton([
    Transaction(0, [Op.w(0, 100)]),
    Transaction(1, [Op.pr(('eq','v',100))]),
], n_keys=1)
CASES.append(case("pred-read missing-row (real-time T0<T1)",
                  "serializable", sk,
                  pred_reads={(1, 0): []},
                  start_ns={0: 0, 1: 2}, commit_ns={0: 1, 1: 3}))

# 26. multi-reader DELETE phantom under :all: T0 reads pred=all = full;
#     T1 deletes; T2 reads pred=all = post-delete. Sequential commits.
#     Strict-ser. Locks in the predicate-read DELETE-precedes-reader fix
#     (the encoder used to incorrectly require non_matching_options for
#     DELETE writers since predicate_matches(:all, k, -1) is True).
sk = Skeleton([
    Transaction(0, [Op.pr(('all',))]),
    Transaction(1, [Op.delete(0)]),
    Transaction(2, [Op.pr(('all',))]),
], n_keys=2)
CASES.append(case("S2-shape DELETE pred=all sequential", "strict-serializable", sk,
                  pred_reads={(0, 0): [(0, 0), (1, 0)], (2, 0): [(1, 0)]},
                  start_ns={0: 0, 1: 2, 2: 4},
                  commit_ns={0: 1, 1: 3, 2: 5}))

# 27. neq-analogue of case 26: predicate_matches('neq',v,0, -1)=True
#     because -1 != 0, so the same DELETE-pred-absence fix is needed
#     for `neq,v,0`. Multi-reader DELETE phantom under neq predicate.
sk = Skeleton([
    Transaction(0, [Op.w(0, 100)]),
    Transaction(1, [Op.pr(('neq', 'v', 0))]),
    Transaction(2, [Op.delete(0)]),
    Transaction(3, [Op.pr(('neq', 'v', 0))]),
], n_keys=1)
CASES.append(case("S2-shape DELETE pred=neq,v,0 sequential",
                  "strict-serializable", sk,
                  pred_reads={(1, 0): [(0, 100)], (3, 0): []},
                  start_ns={0: 0, 1: 2, 2: 4, 3: 6},
                  commit_ns={0: 1, 1: 3, 2: 5, 3: 7}))

# 28. multi-writes-of-same-key: T0 writes (0,100) then (0,200); T0
#     commits; T1 reads key 0 = 200. Per MVCC last-write-wins, only
#     the FINAL write 200 is visible after commit. Strict-serializable.
#     Per RED_TEAM_E13_ROUND3 finding 1.
sk = Skeleton([
    Transaction(0, [Op.w(0, 100), Op.w(0, 200)]),
    Transaction(1, [Op.r(0)]),
], n_keys=1)
CASES.append(case("multi-write last-wins (T1 reads final value)",
                  "strict-serializable", sk,
                  point_reads={(1, 0): 200},
                  start_ns={0: 0, 1: 2}, commit_ns={0: 1, 1: 3}))

# 29. multi-writes intermediate-value-impossible: T0 writes (0,100) then
#     (0,200); T0 commits; T1 reads key 0 = 100 (the INTERMEDIATE,
#     invisible-after-commit value). Should be impossible at any level.
sk = Skeleton([
    Transaction(0, [Op.w(0, 100), Op.w(0, 200)]),
    Transaction(1, [Op.r(0)]),
], n_keys=1)
CASES.append(case("multi-write intermediate-value impossible",
                  "(none)", sk,
                  point_reads={(1, 0): 100},
                  start_ns={0: 0, 1: 2}, commit_ns={0: 1, 1: 3}))

# 30. own-DELETE then pred-read with negative-literal predicate: T0
#     deletes key 0, then pred-reads with `lt,v,0`. Per RED_TEAM_E13_ROUND4
#     finding 1, this exposed the DELETE_SENTINEL (-1) leak through
#     predicate_matches — pre-fix E13 returned `rc`. Strict-ser.
sk = Skeleton([
    Transaction(0, [Op.delete(0), Op.pr(('lt', 'v', 0))]),
], n_keys=1)
CASES.append(case("own-DELETE then pred-read (sentinel-leak guard)",
                  "strict-serializable", sk,
                  pred_reads={(0, 1): []}))

# 31. own-DELETE then pred-read with `all`: also exercises the sentinel-
#     leak path because :all matches DELETE_SENTINEL=-1 trivially.
sk = Skeleton([
    Transaction(0, [Op.delete(0), Op.pr(('all',))]),
], n_keys=1)
CASES.append(case("own-DELETE then pred-read=all (sentinel-leak guard)",
                  "strict-serializable", sk,
                  pred_reads={(0, 1): []}))

# 32. WRITE-after-own-DELETE no-op (PG UPDATE semantics): T0 deletes
#     key 0, then writes (0, 100) — UPDATE-on-absent-row is a no-op,
#     so the WRITE doesn't bring the row back. T0 then reads key 0 =
#     NULL (consistent with PG-UPDATE). Per RED_TEAM_E13_ROUND5 f1.
sk = Skeleton([
    Transaction(0, [Op.delete(0), Op.w(0, 100), Op.r(0)]),
], n_keys=1)
CASES.append(case("WRITE-after-DELETE-then-NULL-read (PG UPDATE no-op)",
                  "strict-serializable", sk,
                  point_reads={(0, 2): None}))

# 33. INSERT-DELETE-WRITE chain in same tx: T0 inserts (0, 50),
#     deletes, then writes (0, 99). The WRITE is a no-op on the
#     deleted row. T0 reads key 0 = NULL afterward. Strict-ser.
sk = Skeleton([
    Transaction(0, [Op.insert(0, 50), Op.delete(0), Op.w(0, 99), Op.r(0)]),
], n_keys=1)
CASES.append(case("INSERT-DELETE-WRITE-NULL chain (PG UPDATE no-op)",
                  "strict-serializable", sk,
                  point_reads={(0, 3): None}))

# 34. user value -1 doesn't collide with internal DELETE sentinel
#     (RED_TEAM_E13_ROUND6 finding 1). T0 writes (0, -1); T1 reads -1.
sk = Skeleton([
    Transaction(0, [Op.w(0, -1)]),
    Transaction(1, [Op.r(0)]),
], n_keys=1)
CASES.append(case("user value -1 (no DELETE_SENTINEL collision)",
                  "strict-serializable", sk,
                  point_reads={(1, 0): -1},
                  start_ns={0: 0, 1: 2}, commit_ns={0: 1, 1: 3}))

# 35. T0 writes (0, -1) committed; T1 reads NULL — must be rejected.
#     Pre-fix the DELETE_SENTINEL collision treated w(k,-1) as a delete
#     and false-accepted the NULL read.
sk = Skeleton([
    Transaction(0, [Op.w(0, -1)]),
    Transaction(1, [Op.r(0)]),
], n_keys=1)
CASES.append(case("write -1 then NULL read impossible",
                  "(none)", sk,
                  point_reads={(1, 0): None},
                  start_ns={0: 0, 1: 2}, commit_ns={0: 1, 1: 3}))

# 36. cross-tx WRITE-after-DELETE no-op (RED_TEAM_E13_ROUND6 finding 2):
#     T0 = [w(0, 1), delete(0), w(0, 99)]; T1 reads key 0. The W-D-W
#     chain leaves the row absent (UPDATE on absent row is no-op).
#     T1's read should be NULL, not 99.
sk = Skeleton([
    Transaction(0, [Op.w(0, 1), Op.delete(0), Op.w(0, 99)]),
    Transaction(1, [Op.r(0)]),
], n_keys=1)
CASES.append(case("cross-tx W-D-W chain effective DELETE",
                  "strict-serializable", sk,
                  point_reads={(1, 0): None},
                  start_ns={0: 0, 1: 2}, commit_ns={0: 1, 1: 3}))

# 37. cross-tx W-D-W chain reading 99 must be rejected — the WRITE after
#     DELETE is a no-op so the value 99 is never committed.
sk = Skeleton([
    Transaction(0, [Op.w(0, 1), Op.delete(0), Op.w(0, 99)]),
    Transaction(1, [Op.r(0)]),
], n_keys=1)
CASES.append(case("cross-tx W-D-W reading 99 impossible",
                  "(none)", sk,
                  point_reads={(1, 0): 99},
                  start_ns={0: 0, 1: 2}, commit_ns={0: 1, 1: 3}))

# 38. malformed predicate result-set: pred-read returns a row whose
#     value doesn't match the predicate. Per RED_TEAM_E13_ROUND7
#     finding 1 — pre-fix only RC rejected; SI/SER/strict-SER admitted
#     the malformed row.
sk = Skeleton([
    Transaction(0, [Op.pr(('eq', 'v', 100))]),
], n_keys=2)
CASES.append(case("malformed pred result (row doesn't match pred)",
                  "(none)", sk,
                  pred_reads={(0, 0): [(0, 0)]}))

# 39. malformed pred result with cross-tx writer: T0 reads pred=eq,v,100;
#     T1 writes (0, 50). T0's pred-read returns [(0, 50)]. The row 50
#     doesn't match v=100; impossible result regardless of ordering.
sk = Skeleton([
    Transaction(0, [Op.pr(('eq', 'v', 100))]),
    Transaction(1, [Op.w(0, 50)]),
], n_keys=2)
CASES.append(case("malformed pred result with cross-tx writer",
                  "(none)", sk,
                  pred_reads={(0, 0): [(0, 50)]},
                  start_ns={0: 0, 1: 2}, commit_ns={0: 1, 1: 3}))

# 40. v=0 read on insertable key with no committed v=0 inserter:
#     impossible (round-8 finding 1). T0 reads key 0 = 0; T1 inserts
#     (0, 7). The read of v=0 should be rejected — key isn't initially
#     populated, and no committed inserter writes 0.
sk = Skeleton([
    Transaction(0, [Op.r(0)]),
    Transaction(1, [Op.insert(0, 7)]),
], n_keys=1)
CASES.append(case("v=0 read on insertable key (no v=0 inserter)",
                  "(none)", sk,
                  point_reads={(0, 0): 0}))

# 41. legitimate v=0 read on insertable key with v=0 inserter: T1
#     inserts (0, 0) and commits before T0; T0 reads 0. Strict-ser.
sk = Skeleton([
    Transaction(0, [Op.r(0)]),
    Transaction(1, [Op.insert(0, 0)]),
], n_keys=1)
CASES.append(case("v=0 read on insertable key (v=0 inserter)",
                  "strict-serializable", sk,
                  point_reads={(0, 0): 0},
                  start_ns={0: 2, 1: 0}, commit_ns={0: 3, 1: 1}))

# 42. predicate-read variant of round-8 bug: pred-read returns (0, 0)
#     on insertable key whose only inserter writes 7. Impossible.
sk = Skeleton([
    Transaction(0, [Op.pr(('all',))]),
    Transaction(1, [Op.insert(0, 7)]),
], n_keys=1)
CASES.append(case("pred-read v=0 on insertable key (no v=0 inserter)",
                  "(none)", sk,
                  pred_reads={(0, 0): [(0, 0)]}))

# 43. RC must reject RYOW violations (round-9 finding 1, point read).
#     T0 writes (0, 7) then reads key 0 = 0. Own-write disagreement.
sk = Skeleton([
    Transaction(0, [Op.w(0, 7), Op.r(0)]),
], n_keys=1)
CASES.append(case("RC RYOW point-read violation",
                  "(none)", sk,
                  point_reads={(0, 1): 0}))

# 44. RC must reject RYOW violations (round-9 finding 1, predicate read).
#     T0 inserts (0, 5) then pred-reads where (0, 5) should match —
#     if the result is [], that's a RYOW violation.
sk = Skeleton([
    Transaction(0, [Op.insert(0, 5), Op.pr(('eq', 'v', 5))]),
], n_keys=1)
CASES.append(case("RC RYOW pred-read missing own-insert",
                  "(none)", sk,
                  pred_reads={(0, 1): []}))

# 45. out-of-range key in predicate result-set (round-10 finding 1).
#     pred-read result includes key 99 but n_keys=1. The per-key loop
#     in SI/SER/strict-SER only iterates range(n_keys); pre-fix the OOR
#     row sneaked through. Now caught in per-row pre-pass.
sk = Skeleton([
    Transaction(0, [Op.pr(('eq', 'v', 12345))]),
], n_keys=1)
CASES.append(case("OOR-key in pred-result (lattice inversion)",
                  "(none)", sk,
                  pred_reads={(0, 0): [(99, 12345)]}))

# 46. OOR own-INSERT missing from pred result (round-11 finding 1).
#     T0 inserts key 99 at value 5 (OOR — n_keys=1), then pred-reads
#     eq,v,5. Empty result violates RYOW; pre-fix only RC caught this.
sk = Skeleton([
    Transaction(0, [Op.insert(99, 5), Op.pr(('eq', 'v', 5))]),
], n_keys=1)
CASES.append(case("OOR own-INSERT missing from pred RYOW",
                  "(none)", sk,
                  pred_reads={(0, 1): []}))

# 47. cross-tx OOR-key INSERT missing from pred result with real-time
#     evidence (round-12 finding 1, uniform-inflation bug). T0 inserts
#     (5, 100) committed; T1 reads pred(eq,v,100) returning [].
#     Real-time T0<T1 forces strict-SER to reject (T1 should see (5,100)).
sk = Skeleton([
    Transaction(0, [Op.insert(5, 100)]),
    Transaction(1, [Op.pr(('eq', 'v', 100))]),
], n_keys=1)
CASES.append(case("cross-tx OOR INSERT missing from pred (real-time)",
                  "serializable", sk,
                  pred_reads={(1, 0): []},
                  start_ns={0: 0, 1: 2}, commit_ns={0: 1, 1: 3}))

# 48. H17 wrinkle regression (RED_TEAM_H11_FAMILY Mutation 4). Pre-fix
#     E13 returned strict-ser PASS via the model T2 < T0 < T1 < T3 —
#     the DELETE-before-INSERT escape. cp correctly rejected at SER
#     with G-single-item. Post-fix the inserter-before-deleter
#     constraint forces pos[T1] < pos[T2], which combined with T0 < T1
#     (T1 reads-from T0, point_read (1,1)=1) and T2 < T0 (anti-dep
#     from T2's r(0)=0 against T0's w(0,1)) yields a cycle. Both SER
#     and strict-SER now reject. Since this case lacks observable
#     evidence anchoring B-style "key 1 inserted-then-deleted before
#     T0's snapshot" — T0's pred-read returning [] is consistent with
#     the unborn branch — RC may still accept under the SI-encoder's
#     unborn explanation; we expect read-committed as the strongest.
sk = Skeleton([
    Transaction(0, [Op.pr(('eq', 'v', 50)), Op.w(0, 1)]),
    Transaction(1, [Op.insert(1, 50), Op.r(0)]),
    Transaction(2, [Op.delete(1), Op.r(0)]),
    Transaction(3, [Op.r(1)]),
], n_keys=1)
CASES.append(case("H17 wrinkle (DELETE-before-INSERT cross-tx forbidden)",
                  "read-committed", sk,
                  pred_reads={(0, 0): []},
                  point_reads={(1, 1): 1, (2, 1): 0, (3, 0): 50}))

# 49. H17 R2 Probe 4b/7/9: intra-tx INSERT+DELETE shadowed by cross-tx
#     INSERT. T0:[INSERT(0,50), DELETE(0)] (intra-tx no-op cross-tx);
#     T1:[INSERT(0,60)]; T2:[r(0)=60]. Real-time T0 < T1 < T2.
#     R1 fix wrongly forced pos[T1] < pos[T0] (treating T0 as a
#     cross-tx deleter), making strict-SER fail. R3 narrowing recognizes
#     T0's INSERT-then-DELETE as intra-tx-shadowed (not a genuine
#     cross-tx deleter), emits no pair, and accepts strict-SER —
#     matching cp 0.1.7 and PG 17.6 SERIALIZABLE.
sk = Skeleton([
    Transaction(0, [Op.insert(0, 50), Op.delete(0)]),
    Transaction(1, [Op.insert(0, 60)]),
    Transaction(2, [Op.r(0)]),
], n_keys=1)
CASES.append(case("H17 R2 Probe 4b (intra-tx INS+DEL shadowed by cross-tx INS)",
                  "strict-serializable", sk,
                  point_reads={(2, 0): 60}))

# 50. H17 R2 Probe 11: INSERT-DELETE-INSERT lifecycle. T0:INSERT(5,100);
#     T1:DELETE(5); T2:INSERT(5,200); T3:r(5)=200. Real-time
#     T0 < T1 < T2 < T3. R1 fix wrongly paired T2 (inserter, real-time
#     after T1) with T1 (deleter), forcing pos[T2] < pos[T1] — cycle.
#     R3 narrowing only pairs T0 (inserter, real-time before T1) with
#     T1, leaving T2 as a fresh row instance. Strict-SER accepts —
#     matching cp 0.1.7 and PG 17.6 SERIALIZABLE.
sk = Skeleton([
    Transaction(0, [Op.insert(5, 100)]),
    Transaction(1, [Op.delete(5)]),
    Transaction(2, [Op.insert(5, 200)]),
    Transaction(3, [Op.r(5)]),
], n_keys=6)
CASES.append(case("H17 R2 Probe 11 (INSERT-DELETE-INSERT lifecycle)",
                  "strict-serializable", sk,
                  point_reads={(3, 0): 200}))

# 51. Adversarial sibling of probe 4b: T0 has [DELETE(k), INSERT(k,v)]
#     (DELETE first, INSERT after — effective state INSERT, NOT
#     intra-tx-shadowed for the deleter side because the DELETE here
#     IS a cross-tx no-op against initially-absent k). The point: T0
#     is a "real cross-tx inserter" (its INSERT survived). With T1
#     also INSERTing the same key after, this is a (T0, T1) WW conflict
#     at SI; SER still admits, strict-SER admits via real-time-respecting
#     reorder.
sk = Skeleton([
    Transaction(0, [Op.delete(0), Op.insert(0, 70)]),
    Transaction(1, [Op.r(0)]),
], n_keys=1)
CASES.append(case("DELETE-then-INSERT intra-tx (effective INSERT)",
                  "strict-serializable", sk,
                  point_reads={(1, 0): 70},
                  start_ns={0: 0, 1: 2}, commit_ns={0: 1, 1: 3}))

# 52. H17 R4 regression: INSERT-DELETE pair with NO downstream observable
#     read of the inserted row. Pre-R4 the H17 pair `(T0, T1, 2)` fired
#     at SER level even though no tx observed (2)=100, over-stricting
#     the encoder vs cp (cp says strict-SER on this shape; per
#     RED_TEAM_H17_FIX_R3 claim 5 / seed=3 i=37). R4 narrowing gates
#     filter 3 on a downstream observed read of the row instance — at
#     SER (and SI) this pair is now suppressed. The encoder still
#     rejects strict-SER on real-time grounds (real-time T0 < T1
#     forces T0 first; T0 ends with (2)=100; T1 reads (2)=None
#     — contradicts strict-SER). Encoder strongest: SER. Matches cp
#     at SER level (cp also accepts SER); cp accepts strict-SER but
#     that's an unrelated filter-3-real-time residual concern.
sk = Skeleton([
    Transaction(0, [Op.insert(0, 20), Op.delete(0), Op.insert(2, 100)]),
    Transaction(1, [Op.r(2), Op.delete(2)]),
], n_keys=3)
CASES.append(case("H17 R4 regression: INS+DEL no downstream observation (cp SER)",
                  "serializable", sk,
                  point_reads={(1, 0): None}))

# 53. H17 R4 regression sibling (matches seed=1 i=83 shape): cross-tx
#     INS+DEL on key 2 with no downstream observation of (2,50). T0
#     INSERTs (2,50) (along with other ops); T3 DELETEs (2). T2 and T3
#     read (2)=None. Pre-R4 the H17 pair (T0,T3,2) fired at SER level
#     even though (2)=50 is never observed; cp says SER (the inserter
#     can be ordered after the deleter as a fresh row instance the
#     deleter doesn't see). R4 narrowing suppresses the SER pair;
#     encoder accepts SER. Matches cp's SER acceptance for this shape.
sk = Skeleton([
    Transaction(0, [Op.r(0), Op.insert(2, 50)]),
    Transaction(1, [Op.insert(1, 100)]),
    Transaction(2, [Op.r(2)]),
    Transaction(3, [Op.r(2), Op.delete(2), Op.r(2)]),
], n_keys=2)
CASES.append(case("H17 R4 regression: cross-tx INS+DEL no observable read of inserted value",
                  "serializable", sk,
                  point_reads={(0, 0): 0, (2, 0): None, (3, 0): None, (3, 2): None},
                  start_ns={0: 0, 1: 2, 2: 4, 3: 6},
                  commit_ns={0: 1, 1: 3, 2: 5, 3: 7}))

# 54. H18 smallest witness: T0:INSERT(0,1); T1:WRITE(0,2); T2:r(0)=2.
#     Pre-fix: `_tx_effective_state` returns None for T1 (pure WRITE on
#     insertable key, in-isolation row absent so WRITE no-ops), so
#     `_writers_of_key` drops T1; all four checkers reject as
#     "no committed writer of value 2". Post-fix: T1 is yielded as a
#     pure-WRITE-on-insertable writer with the H18 precondition
#     `pos[T0]<pos[T1]`; brute-force says strict-SER=1 (only
#     T0<T1<T2). Per RED_TEAM_H16_COUNTING_R3 "bug B" / HYPOTHESES.md
#     H18.
sk = Skeleton([
    Transaction(0, [Op.insert(0, 1)]),
    Transaction(1, [Op.w(0, 2)]),
    Transaction(2, [Op.r(0)]),
], n_keys=1)
CASES.append(case("H18 INSERT then pure-WRITE then read=value",
                  "strict-serializable", sk,
                  point_reads={(2, 0): 2},
                  start_ns={0: 0, 1: 2, 2: 4},
                  commit_ns={0: 1, 1: 3, 2: 5}))

# 55. H18 sibling: insertable key, pure-WRITE matching value, with
#     real-time scrambled so commit order != tx-id order. Forces the
#     encoder to actually use commit_ns rather than the tx-index
#     fallback. Inserter T0 still commits before WRITE-er T1, so
#     strict-SER admits.
sk = Skeleton([
    Transaction(0, [Op.insert(5, 7)]),
    Transaction(1, [Op.w(5, 99)]),
    Transaction(2, [Op.r(5)]),
], n_keys=6)
CASES.append(case("H18 widened (insertable key, pure-WRITE, value 99)",
                  "strict-serializable", sk,
                  point_reads={(2, 0): 99},
                  start_ns={0: 0, 1: 2, 2: 4},
                  commit_ns={0: 1, 1: 3, 2: 5}))

# 56. RC propagation regression (per RED_TEAM_H18_FIX.md finding 2):
#     T0:INSERT(0,1) ABORTED; T1:WRITE(0,2); T2:r(0)=2. Pre-R5: post-H18
#     widening of `_writers_of_key_value` yielded T1 as a pure-WRITE
#     writer regardless of inserter status, so `check_rc` accepted
#     (no inserter check at line 591) — UNDER-STRICT BUG. SI/SER/strict
#     correctly reject via `_source_constraint_*` which gates on
#     `_insert_effective_set`. R5 fix: propagate the H18 precondition
#     to RC by gating pure-WRITE-only matching writers on inserter
#     existence.
sk = Skeleton([
    Transaction(0, [Op.insert(0, 1), Op.abort()]),
    Transaction(1, [Op.w(0, 2)]),
    Transaction(2, [Op.r(0)]),
], n_keys=1)
CASES.append(case("H18-R5 aborted inserter + pure-WRITE + read=value",
                  "(none)", sk,
                  point_reads={(2, 0): 2},
                  aborted={0: True, 1: False, 2: False},
                  start_ns={0: 0, 1: 2, 2: 4},
                  commit_ns={0: 1, 1: 3, 2: 5}))

# 57. Symmetric reader-side RYOW gap (per RED_TEAM_H18_FIX.md finding
#     3): T0:INSERT(0,1); T1:[w(0,2), r(0)=1]. T1 has its own
#     pure-WRITE on insertable, then reads 1 (T0's value). Under T0<T1
#     reader's WRITE is effective and RYOW requires r(0)=2; under
#     T1<T0 reader's WRITE no-ops and r(0)=NULL. r(0)=1 is unrealizable
#     in any commit order. Pre-R5 encoder accepted strict-SER because
#     `_own_preceding_write` returns None in-isolation and H18-widened
#     `_writers_of_key_value` admitted T0 as a spurious source. R5 fix:
#     `_own_preceding_write_conditional` detects pure-WRITE-on-
#     insertable readers and rejects when read != own write value.
sk = Skeleton([
    Transaction(0, [Op.insert(0, 1)]),
    Transaction(1, [Op.w(0, 2), Op.r(0)]),
], n_keys=1)
CASES.append(case("H18-R5 reader-side pure-WRITE-on-insertable RYOW",
                  "(none)", sk,
                  point_reads={(1, 1): 1},
                  start_ns={0: 0, 1: 2},
                  commit_ns={0: 1, 1: 3}))

# 58. Sanity check (R5): same shape as 57 but reader's read matches own
#     pure-WRITE. T0:INSERT(0,1); T1:[w(0,2), r(0)=2]. Under T0<T1 the
#     WRITE is effective and RYOW gives r(0)=2 — strict-serializable.
#     Confirms the R5 fix doesn't over-restrict the legitimate case.
sk = Skeleton([
    Transaction(0, [Op.insert(0, 1)]),
    Transaction(1, [Op.w(0, 2), Op.r(0)]),
], n_keys=1)
CASES.append(case("H18-R5 reader-side pure-WRITE RYOW satisfied (sanity)",
                  "strict-serializable", sk,
                  point_reads={(1, 1): 2},
                  start_ns={0: 0, 1: 2},
                  commit_ns={0: 1, 1: 3}))


def normalize(s):
    """Map full consistency-level names to short labels. Keep `s-ser` and
    `ser` distinct so the corpus catches regressions in `check_strict_ser`
    that downgrade strict-ser to plain ser (per RED_TEAM_INSERT_DELETE_FIX
    finding on `normalize`-as-bucketing)."""
    if s is None: return "(none)"
    if s == "strict-serializable": return "s-ser"
    if s == "serializable": return "ser"
    if s == "snapshot-isolation": return "si"
    if s == "read-committed": return "rc"
    return s


def main():
    print(f"Running {len(CASES)} boundary cases through both classifiers (one JVM startup)...")
    e13_verdicts = [e13_classify(c.observation) for c in CASES]
    elle_verdicts = elle_batch([c.observation for c in CASES], timeout_s=300.0)

    print(f"\n{'case':45s}  {'expected':10s}  {'E13':10s}  {'rw-reg':10s}  {'cp':14s}")
    print("-" * 110)
    bad = []
    for c, e13, elle in zip(CASES, e13_verdicts, elle_verdicts):
        e13_n = normalize(e13.strongest_consistency)
        rw_n = normalize(elle.strongest_consistency)
        cp_n = ("unsupported" if not elle.closed_predicate_supported
                else normalize(elle.closed_predicate_strongest))
        exp_n = normalize(c.expected) if c.expected != "(none)" else "(none)"
        e13_ok = "OK" if e13_n == exp_n else "DIFF"
        cp_ok = ("?" if cp_n == "unsupported"
                 else "OK" if cp_n == exp_n else "DIFF")
        print(f"  {c.name:43s}  {exp_n:10s}  "
              f"{e13_n:7s}{e13_ok:5s}  {rw_n:10s}  {cp_n:12s}{cp_ok:5s}")
        if e13_n != exp_n:
            bad.append((c, e13))

    if bad:
        print("\nE13 verdicts that don't match textbook:")
        for c, e13 in bad:
            print(f"  {c.name}: expected={c.expected} got={e13.strongest_consistency}")
            for n in e13.notes[:3]:
                print(f"    note: {n}")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
