"""H16 property test: SER / strict-SER counts agree with brute-force.

For every boundary case in `e13_boundary_map.py` that's small enough
to enumerate exhaustively (N ≤ 4 committed txs by default), this
script:

1. Enumerates all N! permutations of committed-tx commit order.
2. For each permutation, simulates the underlying PG row-state
   semantics tx-by-tx — applying WRITEs as no-op-on-absent /
   set-on-present, INSERTs and DELETEs honoring
   `_is_initially_populated` for keys that are or aren't initially
   present, predicate reads over the resulting universe — and
   checks whether the simulated reads match the observation.
3. For strict-SER, additionally requires the permutation respect
   real-time precedence (`commit_ns[i] < start_ns[k]` ⇒ i precedes k).
4. Counts permutations that pass.
5. Asserts the result equals `count_ser_orders` /
   `count_strict_ser_orders` on the same observation.

This is a purely independent reproduction — no Z3, no shared logic
with `inference.py` or `counting.py` (it does borrow
`_is_initially_populated` for the universe-bookkeeping rule, since
that is a property of the harness contract not of either checker).

R3 update (per RED_TEAM_H16_COUNTING_R2 Mutation E): the prior
hand-curated 6-case PICK_NAMES list was a sample-bias artifact that
masked 4 disagreements. The corpus is now exercised exhaustively up
to N≤4. The 4 disagreements found by R2:
  - aborted predicate reader (pos[] inflation over aborted txs)
  - WRITE-DELETE-WRITE-NULL (NULL-read encoding excluded pure-WRITE
    no-op writers from the [delete, reader] window)
  - delete-removes-from-pred-result + S2-shape DELETE pred=neq,v,0
    (matching-value encoding allowed DELETE-before-pure-WRITE-on-
    initially-populated which would no-op the writer)
have all been fixed in counting.py and the corpus now agrees with
brute-force.

Inspired by R1 (`docs/red-team/RED_TEAM_H16_COUNTING.md` Mutation 1) which built
exactly this kind of brute-force enumerator and used it to confirm
SER counts on the demo set. Bringing that into the tree as a
runnable property test.

Run with:
    .venv/bin/python -m scripts.h16_counting_property
"""
from __future__ import annotations

import itertools
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from jepsen_smt.counting import (
    count_ser_orders,
    count_strict_ser_orders,
)
from jepsen_smt.harness import Observation
from jepsen_smt.inference import _is_initially_populated, DELETE_SENTINEL
from jepsen_smt.model import OpKind, predicate_matches

from e13_boundary_map import CASES  # noqa: E402


# ---------- Brute-force serial-order simulator ----------


def _initial_db(sk):
    """Return {key: value} for keys that are initially present (value 0)."""
    db = {}
    for k in range(sk.n_keys):
        if _is_initially_populated(sk, k):
            db[k] = 0
    return db


def _apply_tx_committing(db: dict, sk, tid: int) -> dict:
    """Apply tx tid's writes/inserts/deletes to db (mutating). Returns
    db. PG row-state semantics: WRITE no-op on absent, INSERT makes
    present, DELETE makes absent."""
    for op in sk.transactions[tid].ops:
        if op.kind == OpKind.WRITE and op.key is not None:
            if op.key in db:
                db[op.key] = op.value
        elif op.kind == OpKind.INSERT and op.key is not None:
            db[op.key] = op.value
        elif op.kind == OpKind.DELETE and op.key is not None:
            db.pop(op.key, None)
    return db


def _tx_local_view(committed_state: dict, sk, tid: int):
    """Yield (op_idx, op, observed_local_state, db_after_op) for each
    op in tx `tid`, simulated against `committed_state` as the snapshot
    visible at tx start. The local state mutates as the tx writes.
    """
    local = dict(committed_state)
    for op_idx, op in enumerate(sk.transactions[tid].ops):
        yield op_idx, op, dict(local)
        if op.kind == OpKind.WRITE and op.key is not None:
            if op.key in local:
                local[op.key] = op.value
        elif op.kind == OpKind.INSERT and op.key is not None:
            local[op.key] = op.value
        elif op.kind == OpKind.DELETE and op.key is not None:
            local.pop(op.key, None)


def _read_value_local(local: dict, key: int):
    """Point-read of `key` against local view. Returns None if absent,
    else value. Initial-population rule: if the key was initially
    populated and never modified, it's present at 0.
    """
    return local.get(key, None)


def _predicate_rows_local(local: dict, predicate):
    """Return sorted list of (k, v) for every (k, v) in local that
    matches `predicate`."""
    rows = []
    for k, v in local.items():
        if predicate_matches(predicate, k, v):
            rows.append((k, v))
    return sorted(rows)


def _check_observation_against_serial_order(obs: Observation,
                                             commit_order: tuple) -> bool:
    """Replay the schedule where committed txs commit in the order
    `commit_order` (a permutation of committed tids). Each tx is
    treated as committing instantly: it sees the full state of all
    earlier-committed txs in its snapshot and produces a new committed
    state on its commit. Aborted txs are simulated for their reads
    against the snapshot at their start (we treat their snapshot as
    the committed state at the time they appear in the schedule —
    here, we conservatively let them see only earlier-committed-tids).

    For each read / predicate read in obs, check that the simulated
    value matches.
    """
    sk = obs.skeleton
    # Build a per-tx snapshot: for tx at position p in commit_order,
    # snapshot = state after committing all txs at positions 0..p-1.
    # Then simulate the tx's ops locally against the snapshot, gathering
    # what it should read.
    db = _initial_db(sk)
    snapshots = {}
    for tid in commit_order:
        snapshots[tid] = dict(db)
        _apply_tx_committing(db, sk, tid)

    # Aborted txs: not in commit_order. For their reads we need a
    # snapshot too. We'll let them see the initial DB (they had to
    # have started before any of the committed txs to have a coherent
    # serial story). The boundary corpus doesn't lean on aborted-tx
    # reads being right, so this is a defensible default; if a case
    # depended on it we'd need richer info.
    aborted_snapshot = _initial_db(sk)

    def snap_for(tid):
        if tid in snapshots:
            return snapshots[tid]
        return aborted_snapshot

    # Verify reads
    for (tid, op_idx), v in obs.reads.items():
        snapshot = snap_for(tid)
        local = dict(snapshot)
        # Replay this tx's ops up to op_idx, mutating local view.
        for j, op, _ in _tx_local_view(snapshot, sk, tid):
            if j == op_idx:
                if op.kind != OpKind.READ:
                    return False
                obs_v = _read_value_local(local, op.key)
                # obs reads use None for absent; v=None matches None.
                if v is None and obs_v is None:
                    break
                if v is None or obs_v is None:
                    return False
                if obs_v != v:
                    return False
                break
            # Mutate local view by replaying the op
            if op.kind == OpKind.WRITE and op.key is not None:
                if op.key in local:
                    local[op.key] = op.value
            elif op.kind == OpKind.INSERT and op.key is not None:
                local[op.key] = op.value
            elif op.kind == OpKind.DELETE and op.key is not None:
                local.pop(op.key, None)

    # Verify predicate reads
    for (tid, op_idx), expected_rows in obs.predicate_reads.items():
        snapshot = snap_for(tid)
        local = dict(snapshot)
        op = sk.transactions[tid].ops[op_idx]
        if op.predicate is None:
            continue
        for j, prev_op, _ in _tx_local_view(snapshot, sk, tid):
            if j == op_idx:
                actual = _predicate_rows_local(local, op.predicate)
                if sorted(expected_rows) != actual:
                    return False
                break
            if prev_op.kind == OpKind.WRITE and prev_op.key is not None:
                if prev_op.key in local:
                    local[prev_op.key] = prev_op.value
            elif prev_op.kind == OpKind.INSERT and prev_op.key is not None:
                local[prev_op.key] = prev_op.value
            elif prev_op.kind == OpKind.DELETE and prev_op.key is not None:
                local.pop(prev_op.key, None)

    return True


def _respects_realtime(obs: Observation, commit_order: tuple) -> bool:
    """True iff for every i, k in commit_order with i appearing earlier
    than k in the order: NOT (commit_ns[k] < start_ns[i]).

    Equivalently, real-time precedence: if commit_ns[a] < start_ns[b]
    in wall-clock, then a must appear before b in commit_order.
    """
    if not obs.start_ns or not obs.commit_ns:
        return True
    pos = {tid: i for i, tid in enumerate(commit_order)}
    for a in commit_order:
        for b in commit_order:
            if a == b:
                continue
            ca = obs.commit_ns.get(a)
            sb = obs.start_ns.get(b)
            if ca is None or sb is None:
                continue
            if ca < sb and not (pos[a] < pos[b]):
                return False
    return True


def _committed_tids(obs: Observation) -> list[int]:
    return [i for i in range(obs.skeleton.n_txns)
            if not obs.aborted.get(i, False)]


def brute_count_ser(obs: Observation) -> int:
    """Exhaustively enumerate N! commit orders and count those whose
    simulated reads match obs.reads / obs.predicate_reads."""
    committed = _committed_tids(obs)
    count = 0
    for perm in itertools.permutations(committed):
        if _check_observation_against_serial_order(obs, perm):
            count += 1
    return count


def brute_count_strict_ser(obs: Observation) -> int:
    """As brute_count_ser, but additionally require real-time
    precedence."""
    committed = _committed_tids(obs)
    count = 0
    for perm in itertools.permutations(committed):
        if not _respects_realtime(obs, perm):
            continue
        if _check_observation_against_serial_order(obs, perm):
            count += 1
    return count


# ---------- Test harness ----------


N_LIMIT = 5  # enumerate up to 5! = 120 permutations per case (R4 H18 fix)


def main():
    print("=== H16 property test: brute-force SER / strict-SER vs counting.py ===\n")
    print(f"Sweeping every boundary case with N <= {N_LIMIT} committed txs.\n")
    print(f"{'case':<55} {'brute SER':>10} {'E13 SER':>10} "
          f"{'brute s-SER':>12} {'E13 s-SER':>10}")
    print("-" * 100)
    failures = []
    assertions = 0
    n_cases = 0
    skipped = 0
    for c in CASES:
        n_committed = len(_committed_tids(c.observation))
        if n_committed > N_LIMIT:
            skipped += 1
            continue
        n_cases += 1
        brute_ser = brute_count_ser(c.observation)
        e13_ser = count_ser_orders(c.observation,
                                   max_models=2000,
                                   time_budget_s=20.0)
        brute_strict = brute_count_strict_ser(c.observation)
        e13_strict = count_strict_ser_orders(c.observation,
                                             max_models=2000,
                                             time_budget_s=20.0)
        print(f"{c.name:<55} {brute_ser:>10} {e13_ser.count:>10} "
              f"{brute_strict:>12} {e13_strict.count:>10}")
        assertions += 2
        if brute_ser != e13_ser.count:
            failures.append(
                f"{c.name}: brute SER={brute_ser} but E13 SER={e13_ser.count}")
        if brute_strict != e13_strict.count:
            failures.append(
                f"{c.name}: brute strict-SER={brute_strict} but E13 "
                f"strict-SER={e13_strict.count}")

    print()
    print(f"({skipped} cases skipped: N > {N_LIMIT})")
    if failures:
        print(f"FAIL: {len(failures)} mismatch(es) over {n_cases} cases:")
        for f in failures:
            print(f"  - {f}")
        sys.exit(1)
    print(f"PASS ({assertions} assertions on {n_cases} cases)")


if __name__ == "__main__":
    main()
