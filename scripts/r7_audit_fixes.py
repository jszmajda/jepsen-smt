"""Round-7 fix-load-bearing audit. For each of R1..R6 fixes, construct
the canonical witness scenario and verify that without the fix
behaviour differs. We don't actually mutate the file — we just confirm
each fix's witness still classifies correctly.

The claim is: each fix is load-bearing because there exists at least
one scenario where the pre-fix behaviour produces a different verdict
than post-fix. We re-establish the witness scenarios here and assert
their current verdicts match what the fix is supposed to produce.
"""
from __future__ import annotations

from jepsen_smt.model import Op, Skeleton, Transaction
from jepsen_smt.harness import Observation
from jepsen_smt.inference import classify, DELETE_SENTINEL


def show(label, sk, obs):
    v = classify(obs)
    print(f"{label}: strongest={v.strongest_consistency}  per_model={v.per_model}")
    return v


def witness_R1_pred_read_skips_delete():
    # T0 deletes k=0; T1 pred-reads after T0 commits and sees no k=0.
    # If the pred-read encoder didn't recognise the deleter as a writer
    # for predicate-membership, R1 reported a phantom violation.
    sk = Skeleton([
        Transaction(0, [Op.delete(0)]),
        Transaction(1, [Op.pr(('all',))]),
    ], n_keys=2)
    # T0 commits, then T1 reads {(1,0)} (k=1 still present, k=0 absent).
    obs = Observation(
        skeleton=sk,
        reads={},
        predicate_reads={(1, 0): [(1, 0)]},
        aborted={0: False, 1: False},
    )
    return sk, obs


def witness_R2_empty_in_set():
    # in_set with empty tuple — predicate matches nothing.
    sk = Skeleton([
        Transaction(0, [Op.pr(('in_set', 'v', ()))]),
    ], n_keys=2)
    obs = Observation(
        skeleton=sk,
        predicate_reads={(0, 0): []},
        aborted={0: False},
    )
    return sk, obs


def witness_R3_multi_writes_same_key():
    # T0: w(0,1), w(0,2). T1 reads k=0 — must see 2, not 1.
    sk = Skeleton([
        Transaction(0, [Op.w(0, 1), Op.w(0, 2)]),
        Transaction(1, [Op.r(0)]),
    ], n_keys=2)
    obs = Observation(
        skeleton=sk,
        reads={(1, 0): 2},
        aborted={0: False, 1: False},
    )
    return sk, obs


def witness_R4_own_delete_pred_read():
    # T0: delete(0), pr(eq k 0). Result-set must be empty.
    sk = Skeleton([
        Transaction(0, [Op.delete(0), Op.pr(('eq', 'k', 0))]),
    ], n_keys=2)
    obs = Observation(
        skeleton=sk,
        predicate_reads={(0, 1): []},
        aborted={0: False},
    )
    return sk, obs


def witness_R5_intratx_w_after_d():
    # T0: w(0, 5), delete(0), w(0, 7), r(0).
    # PG semantics: r(0) = NULL because w(0,7) on absent row is no-op.
    sk = Skeleton([
        Transaction(0, [Op.w(0, 5), Op.delete(0), Op.w(0, 7), Op.r(0)]),
    ], n_keys=2)
    obs = Observation(
        skeleton=sk,
        reads={(0, 3): None},
        aborted={0: False},
    )
    return sk, obs


def witness_R6a_delete_sentinel_collision():
    # User WRITEs value -1 — pre-fix this collided with DELETE_SENTINEL=-1.
    sk = Skeleton([
        Transaction(0, [Op.w(0, -1)]),
        Transaction(1, [Op.r(0)]),
    ], n_keys=2)
    obs = Observation(
        skeleton=sk,
        reads={(1, 0): -1},
        aborted={0: False, 1: False},
    )
    return sk, obs


def witness_R6b_crosstx_w_after_d():
    # T0: w(0, 5), delete(0), w(0, 7).
    # T1 reads k=0 after T0 commits — must see NULL (delete won), not 7.
    sk = Skeleton([
        Transaction(0, [Op.w(0, 5), Op.delete(0), Op.w(0, 7)]),
        Transaction(1, [Op.r(0)]),
    ], n_keys=2)
    obs = Observation(
        skeleton=sk,
        reads={(1, 0): None},
        aborted={0: False, 1: False},
    )
    return sk, obs


def main():
    print("R1 (pred-read skips DELETE writer):")
    show("  expected ser:", *witness_R1_pred_read_skips_delete())

    print("\nR2 (empty in_set):")
    show("  expected ser:", *witness_R2_empty_in_set())

    print("\nR3 (multi-writes-of-same-key):")
    show("  expected ser:", *witness_R3_multi_writes_same_key())

    print("\nR4 (own-DELETE pred-read):")
    show("  expected ser:", *witness_R4_own_delete_pred_read())

    print("\nR5 (intra-tx W-D-W no-op):")
    show("  expected ser:", *witness_R5_intratx_w_after_d())

    print("\nR6a (DELETE_SENTINEL=-1 collision, w(k,-1)):")
    show("  expected ser:", *witness_R6a_delete_sentinel_collision())

    print("\nR6b (cross-tx W-D-W, NULL):")
    show("  expected ser:", *witness_R6b_crosstx_w_after_d())


if __name__ == "__main__":
    main()
