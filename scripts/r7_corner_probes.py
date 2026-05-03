"""Round-7 corner probes: pathological cases.

Each probe checks E13's response to deliberately weird inputs. We want
to ensure the validator either rejects malformed observations or
classifies them correctly.
"""
from __future__ import annotations

from jepsen_smt.model import Op, Skeleton, Transaction
from jepsen_smt.harness import Observation
from jepsen_smt.inference import classify, DELETE_SENTINEL


def show(label, obs):
    v = classify(obs)
    print(f"  {label}: strongest={v.strongest_consistency}")
    if v.notes:
        for n in v.notes[:2]:
            print(f"    note: {n[:120]}")


def C1_sentinel_string_in_obs():
    """Adversarial: harness reports DELETE_SENTINEL string in reads
    (must be rejected by _validate_no_sentinel_leak)."""
    sk = Skeleton([
        Transaction(0, [Op.r(0)]),
    ], n_keys=1)
    obs = Observation(skeleton=sk, reads={(0, 0): DELETE_SENTINEL}, aborted={0: False})
    show("C1 read returns DELETE_SENTINEL — must be rejected", obs)


def C2_sentinel_string_in_pred():
    """Predicate result includes DELETE_SENTINEL — must be rejected."""
    sk = Skeleton([
        Transaction(0, [Op.pr(('all',))]),
    ], n_keys=2)
    obs = Observation(
        skeleton=sk,
        predicate_reads={(0, 0): [(0, DELETE_SENTINEL), (1, 0)]},
        aborted={0: False},
    )
    show("C2 pred result has DELETE_SENTINEL row — must be rejected", obs)


def C3_pred_match_int_neg1():
    """Adversarial: user predicate eq v -1 + tx writes -1.
    Verifies R6a fix: -1 is no longer a sentinel collision.
    Pre-fix, this would have been confused with DELETE."""
    sk = Skeleton([
        Transaction(0, [Op.w(0, -1)]),
        Transaction(1, [Op.pr(('eq', 'v', -1))]),
    ], n_keys=2)
    obs = Observation(
        skeleton=sk,
        predicate_reads={(1, 0): [(0, -1)]},
        aborted={0: False, 1: False},
    )
    show("C3 pr(eq v -1) sees row written by w(k,-1)", obs)


def C4_aborted_tx_writes_dont_count():
    """Aborted tx wrote a value; observer should not see it."""
    sk = Skeleton([
        Transaction(0, [Op.w(0, 99), Op.abort()]),
        Transaction(1, [Op.r(0)]),
    ], n_keys=2)
    # T1 reads 99 — should be inconsistent (T0 aborted).
    obs = Observation(
        skeleton=sk,
        reads={(1, 0): 99},
        aborted={0: True, 1: False},
    )
    show("C4 r=99 from aborted T0 (must reject)", obs)
    # T1 reads 0 (correct: T0 rolled back)
    obs = Observation(
        skeleton=sk,
        reads={(1, 0): 0},
        aborted={0: True, 1: False},
    )
    show("C4 r=0 from aborted T0 (correct)", obs)


def C5_long_chain_5_concurrent_with_pred():
    """5 concurrent txs, complex with predicates."""
    n = 5
    pred = ('eq', 'v', 100)
    txns = []
    for i in range(n):
        if i == 0:
            txns.append(Transaction(0, [Op.pr(pred), Op.pr(pred)]))
        else:
            txns.append(Transaction(i, [Op.w(i - 1, 100 + i)]))
    sk = Skeleton(txns, n_keys=n)
    # Adversarial: T0 sees [(2, 102)] in first read but [(3, 103)] in second
    # — phantom mid-tx (must reject for SI/SER).
    obs = Observation(
        skeleton=sk,
        predicate_reads={(0, 0): [], (0, 1): []},
        aborted={i: False for i in range(n)},
    )
    show("C5 5-tx concurrent: T0 sees nothing twice (correct)", obs)
    # Now corrupt: T0 sees a value the writer wrote
    obs = Observation(
        skeleton=sk,
        predicate_reads={(0, 0): [(2, 103)], (0, 1): [(2, 103)]},
        aborted={i: False for i in range(n)},
    )
    show("C5 5-tx: T0 sees (2,103) — but no tx writes that value (must fail)", obs)


def C6_complex_concurrent_idl():
    """8 concurrent transactions, mix of inserts/deletes/writes."""
    sk = Skeleton([
        Transaction(0, [Op.pr(('all',))]),
        Transaction(1, [Op.insert(2, 100)]),
        Transaction(2, [Op.delete(0)]),
        Transaction(3, [Op.w(1, 50)]),
        Transaction(4, [Op.r(0)]),
        Transaction(5, [Op.r(1)]),
        Transaction(6, [Op.r(2)]),
        Transaction(7, [Op.pr(('all',))]),
    ], n_keys=2)
    # All commits; final state is k=1=50, k=2=100, k=0 absent.
    obs = Observation(
        skeleton=sk,
        reads={(4, 0): None, (5, 0): 50, (6, 0): 100},
        predicate_reads={(0, 0): [(1, 50), (2, 100)], (7, 0): [(1, 50), (2, 100)]},
        aborted={i: False for i in range(8)},
    )
    show("C6 8-tx complex final-state-correct", obs)


def C7_insert_after_delete_outside():
    """T0 deletes k. T1 INSERTs k after. Observer reads new value."""
    sk = Skeleton([
        Transaction(0, [Op.delete(0)]),
        Transaction(1, [Op.insert(0, 200)]),  # PG: this would conflict
        Transaction(2, [Op.r(0)]),
    ], n_keys=1)
    # T2 reads 200 (T1's inserted value) — semantically valid only if
    # T0 commits before T1 starts and T1 commits before T2 starts.
    obs = Observation(
        skeleton=sk,
        reads={(2, 0): 200},
        aborted={0: False, 1: False, 2: False},
    )
    show("C7 D-then-I-then-r(200)", obs)


def C8_pred_with_value_zero_eq():
    """pr(eq v 0) — matches initial state. Adversarial: result claims
    nothing matches (although initial state matches all)."""
    sk = Skeleton([
        Transaction(0, [Op.pr(('eq', 'v', 0))]),
    ], n_keys=3)
    # Adversarial: result is [] — but every initial row has v=0
    obs = Observation(
        skeleton=sk,
        predicate_reads={(0, 0): []},
        aborted={0: False},
    )
    show("C8 pr(eq v 0) sees nothing (would be wrong for SER)", obs)


def main():
    C1_sentinel_string_in_obs()
    C2_sentinel_string_in_pred()
    C3_pred_match_int_neg1()
    C4_aborted_tx_writes_dont_count()
    C5_long_chain_5_concurrent_with_pred()
    C6_complex_concurrent_idl()
    C7_insert_after_delete_outside()
    C8_pred_with_value_zero_eq()


if __name__ == "__main__":
    main()
