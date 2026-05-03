"""Round-7 targeted edge probes — patterns rounds 1-6 may not have hit.

Each probe constructs a hand-crafted skeleton/observation that
exercises a specific code path. We check E13's verdict against what we
believe is the correct answer.

Probe families:
  P1: INT_MIN/INT_MAX as user values across w / r / pred
  P2: Long INSERT-DELETE-INSERT-DELETE chains (10+ alternations)
  P3: predicate matching DELETE_SENTINEL by string
  P4: predicate field=k with extreme key indices
  P5: pred-only multi-tx at edge values
  P6: own-DELETE then own-INSERT then own-DELETE at edge values
  P7: 3-tx W-D-W with concurrent reader (cross-tx)
  P8: predicate eq v 0 (which matches initial state) — boundary on
      "no committed writer of value 0"
"""
from __future__ import annotations

from jepsen_smt.model import Op, Skeleton, Transaction
from jepsen_smt.harness import Observation
from jepsen_smt.inference import classify, DELETE_SENTINEL

INT_MIN = -2**31
INT_MAX = 2**31 - 1


def show(label, obs, expected):
    v = classify(obs)
    got = v.strongest_consistency
    actual = got if got else "(none)"
    ok = "PASS" if (
        (expected == "ser" and got in ("strict-serializable", "serializable"))
        or (expected == "(none)" and got is None)
        or (expected == "rc" and got == "read-committed")
        or (expected == "si" and got == "snapshot-isolation")
    ) else "FAIL"
    print(f"  {ok}  {label}: expected={expected} got={actual}")
    if ok == "FAIL":
        for n in v.notes:
            print(f"      note: {n}")
    return ok == "PASS"


def P1_int_extremes():
    print("P1 INT_MIN / INT_MAX as user values:")
    # T0 writes INT_MIN; T1 reads INT_MIN
    sk = Skeleton([
        Transaction(0, [Op.w(0, INT_MIN)]),
        Transaction(1, [Op.r(0)]),
    ], n_keys=2)
    obs = Observation(skeleton=sk, reads={(1, 0): INT_MIN}, aborted={0: False, 1: False})
    show("w(INT_MIN), r=INT_MIN", obs, "ser")

    # T0 inserts INT_MAX; T1 pred-reads ('eq','v',INT_MAX) sees it
    sk = Skeleton([
        Transaction(0, [Op.insert(2, INT_MAX)]),
        Transaction(1, [Op.pr(('eq', 'v', INT_MAX))]),
    ], n_keys=2)
    obs = Observation(
        skeleton=sk,
        predicate_reads={(1, 0): [(2, INT_MAX)]},
        aborted={0: False, 1: False},
    )
    show("insert(INT_MAX), pred sees it", obs, "ser")

    # T0 writes 0 (initial value collision)
    sk = Skeleton([
        Transaction(0, [Op.w(0, 0)]),
        Transaction(1, [Op.r(0)]),
    ], n_keys=2)
    obs = Observation(skeleton=sk, reads={(1, 0): 0}, aborted={0: False, 1: False})
    show("w(k,0), r=0 (collision with initial)", obs, "ser")


def P2_long_idl_chain():
    print("\nP2 long INSERT-DELETE chains (10+):")
    # T0: insert(0,1), delete(0), insert(0,2), delete(0), ..., insert(0,5), delete(0)
    # End state: absent. T1 reads NULL.
    ops = []
    for i in range(5):
        ops.append(Op.insert(0, i + 1))
        ops.append(Op.delete(0))
    sk = Skeleton([
        Transaction(0, ops),
        Transaction(1, [Op.r(0)]),
    ], n_keys=1)
    obs = Observation(skeleton=sk, reads={(1, 0): None}, aborted={0: False, 1: False})
    show("10-alt insert/delete ending DELETED, r=NULL", obs, "ser")

    # End state: present at value 5. T1 reads 5.
    ops = []
    for i in range(5):
        ops.append(Op.insert(0, i + 1) if i == 0 else Op.w(0, i + 1))
        if i < 4:  # delete only first 4 times, leave present at end
            ops.append(Op.delete(0))
            if i < 4:
                pass
    # Cleaner: alternate insert/delete and end with insert(0, 99)
    ops = []
    present = False
    for i in range(10):
        if i % 2 == 0:
            ops.append(Op.insert(0, i) if not present else Op.w(0, i))
            present = True
        else:
            ops.append(Op.delete(0))
            present = False
    # 10 ops: i=0 insert, 1 delete, 2 insert, 3 delete... ends at i=9 delete
    sk = Skeleton([
        Transaction(0, ops),
        Transaction(1, [Op.r(0)]),
    ], n_keys=1)
    obs = Observation(skeleton=sk, reads={(1, 0): None}, aborted={0: False, 1: False})
    show("10-alt ending with delete, r=NULL", obs, "ser")

    # Same but final state INSERT, T1 reads value
    ops = []
    present = False
    for i in range(11):  # ends at i=10 insert (since 10 even)
        if i % 2 == 0:
            ops.append(Op.insert(0, i + 1) if not present else Op.w(0, i + 1))
            present = True
        else:
            ops.append(Op.delete(0))
            present = False
    sk = Skeleton([
        Transaction(0, ops),
        Transaction(1, [Op.r(0)]),
    ], n_keys=1)
    # last op is insert/w of value 11 (i=10 -> i+1=11)
    obs = Observation(skeleton=sk, reads={(1, 0): 11}, aborted={0: False, 1: False})
    show("11-alt ending insert, r=11", obs, "ser")

    # Adversarial: same as above but T1 reads stale value (5)
    obs = Observation(skeleton=sk, reads={(1, 0): 5}, aborted={0: False, 1: False})
    show("11-alt ending insert, r=5 (intermediate, should fail)", obs, "(none)")


def P3_pred_match_internal_sentinel():
    print("\nP3 user-supplied 'all' predicate matches DELETE_SENTINEL conceptually:")
    # T0 deletes; T1 pred-reads ('all',). Result must NOT include the deleted row.
    sk = Skeleton([
        Transaction(0, [Op.delete(0)]),
        Transaction(1, [Op.pr(('all',))]),
    ], n_keys=2)
    # Correct: result has only k=1
    obs = Observation(
        skeleton=sk,
        predicate_reads={(1, 0): [(1, 0)]},
        aborted={0: False, 1: False},
    )
    show("pr(all) after delete, sees only k=1", obs, "ser")

    # Bad: result includes deleted row at value 0 (phantom membership)
    obs = Observation(
        skeleton=sk,
        predicate_reads={(1, 0): [(0, 0), (1, 0)]},
        aborted={0: False, 1: False},
    )
    show("pr(all) after delete, sees k=0 too (phantom, must fail)", obs, "(none)")


def P4_predicate_on_k_extreme():
    print("\nP4 predicate on key field, extreme indices:")
    # n_keys=4, predicate ('lt','k',2). T0 reads pred, sees k=0, k=1.
    sk = Skeleton([
        Transaction(0, [Op.pr(('lt', 'k', 2))]),
    ], n_keys=4)
    obs = Observation(
        skeleton=sk,
        predicate_reads={(0, 0): [(0, 0), (1, 0)]},
        aborted={0: False},
    )
    show("pr(lt k 2), result {(0,0),(1,0)}", obs, "ser")

    # Bad: result missing k=1
    obs = Observation(
        skeleton=sk,
        predicate_reads={(0, 0): [(0, 0)]},
        aborted={0: False},
    )
    show("pr(lt k 2), missing (1,0) — must fail", obs, "(none)")


def P5_pred_only_multi_tx():
    print("\nP5 multi-tx pred-read only:")
    sk = Skeleton([
        Transaction(0, [Op.pr(('eq', 'v', 100))]),
        Transaction(1, [Op.pr(('eq', 'v', 100))]),
        Transaction(2, [Op.pr(('eq', 'v', 100))]),
    ], n_keys=3)
    # Initial state: all v=0 → no match. All txs return [].
    obs = Observation(
        skeleton=sk,
        predicate_reads={(0, 0): [], (1, 0): [], (2, 0): []},
        aborted={0: False, 1: False, 2: False},
    )
    show("3-tx pred-only, all empty", obs, "ser")

    # Bad: tx 1 sees fabricated row
    obs = Observation(
        skeleton=sk,
        predicate_reads={(0, 0): [], (1, 0): [(0, 100)], (2, 0): []},
        aborted={0: False, 1: False, 2: False},
    )
    show("3-tx pred-only, t1 fabricated (0,100)", obs, "(none)")


def P6_own_delete_insert_delete():
    print("\nP6 own delete-insert-delete chains:")
    # T0: delete(0), insert(0, 7), delete(0), r(0)
    sk = Skeleton([
        Transaction(0, [Op.delete(0), Op.insert(0, 7), Op.delete(0), Op.r(0)]),
    ], n_keys=1)
    obs = Observation(skeleton=sk, reads={(0, 3): None}, aborted={0: False})
    show("own d-i-d, r=NULL", obs, "ser")

    # Same skel, r=7 (RYOW violation since we just deleted)
    obs = Observation(skeleton=sk, reads={(0, 3): 7}, aborted={0: False})
    show("own d-i-d, r=7 (RYOW violation)", obs, "(none)")


def P7_w_d_w_concurrent_reader():
    print("\nP7 cross-tx W-D-W with concurrent reader:")
    # T0: w(0,5), delete(0), w(0,7) — final state DELETED
    # T1: r(0) — should see NULL
    sk = Skeleton([
        Transaction(0, [Op.w(0, 5), Op.delete(0), Op.w(0, 7)]),
        Transaction(1, [Op.r(0)]),
    ], n_keys=1)
    obs = Observation(skeleton=sk, reads={(1, 0): None}, aborted={0: False, 1: False})
    show("T0 W-D-W; T1 r=NULL", obs, "ser")

    # T1 reading 7 (which "would" have been the last write naively)
    obs = Observation(skeleton=sk, reads={(1, 0): 7}, aborted={0: False, 1: False})
    show("T0 W-D-W; T1 r=7 (must be rejected)", obs, "(none)")

    # T1 reading 5 (intermediate)
    obs = Observation(skeleton=sk, reads={(1, 0): 5}, aborted={0: False, 1: False})
    show("T0 W-D-W; T1 r=5 (intermediate, must be rejected)", obs, "(none)")


def P8_pred_match_initial():
    print("\nP8 predicate matches initial value (v=0):")
    sk = Skeleton([
        Transaction(0, [Op.pr(('eq', 'v', 0))]),
    ], n_keys=3)
    obs = Observation(
        skeleton=sk,
        predicate_reads={(0, 0): [(0, 0), (1, 0), (2, 0)]},
        aborted={0: False},
    )
    show("pr(eq v 0), all rows match", obs, "ser")

    # Bad: pred result missing one row
    obs = Observation(
        skeleton=sk,
        predicate_reads={(0, 0): [(0, 0), (2, 0)]},
        aborted={0: False},
    )
    show("pr(eq v 0), missing (1,0)", obs, "(none)")


def P9_deep_overlapping_concurrent():
    print("\nP9 deeply overlapping concurrent txs (5+):")
    # 5 txs each writing the same key — must not all be SER unless w-w can
    # be ordered. With distinct values and reads of all values, this is
    # a stress test on the SMT solver's ordering.
    n = 5
    sk = Skeleton(
        [Transaction(i, [Op.w(0, (i + 1) * 10), Op.r(0)]) for i in range(n)],
        n_keys=1,
    )
    # Each tx reads its own value
    obs = Observation(
        skeleton=sk,
        reads={(i, 1): (i + 1) * 10 for i in range(n)},
        aborted={i: False for i in range(n)},
    )
    show("5-tx all w then own-r, RYOW", obs, "ser")


def P10_own_w_with_value_zero():
    print("\nP10 own w(k,0) followed by r(k):")
    # T0: w(0, 0), r(0). Read should see 0 (own write).
    sk = Skeleton([
        Transaction(0, [Op.w(0, 0), Op.r(0)]),
    ], n_keys=1)
    obs = Observation(skeleton=sk, reads={(0, 1): 0}, aborted={0: False})
    show("own w(k,0), r=0", obs, "ser")

    # T0: w(0, 5), r(0)=0 (didn't see own write)
    sk = Skeleton([
        Transaction(0, [Op.w(0, 5), Op.r(0)]),
    ], n_keys=1)
    obs = Observation(skeleton=sk, reads={(0, 1): 0}, aborted={0: False})
    show("own w(k,5), r=0 (RYOW violation)", obs, "(none)")


def main():
    P1_int_extremes()
    P2_long_idl_chain()
    P3_pred_match_internal_sentinel()
    P4_predicate_on_k_extreme()
    P5_pred_only_multi_tx()
    P6_own_delete_insert_delete()
    P7_w_d_w_concurrent_reader()
    P8_pred_match_initial()
    P9_deep_overlapping_concurrent()
    P10_own_w_with_value_zero()


if __name__ == "__main__":
    main()
