"""E13 lattice-monotonicity property test.

Per RED_TEAM_E13_ROUND11 finding 1: every "RC catches but SI/SER/strict-SER
miss" bug found in rounds 7-11 was a lattice inversion. The lattice
invariant is:

    accept(strict-SER) ⊆ accept(SER) ⊆ accept(SI) ⊆ accept(RC)

If RC rejects an observation, every stronger model must also reject.
Each round 7-11 found a witness violating this invariant.

This script generates random observations (small skeletons, varied
predicates, intentionally-malformed result-sets) and asserts the
invariant. If a future encoder change breaks the invariant, this
property test will surface it before any new red-team round needs
to be run.
"""
from __future__ import annotations
import argparse, random, sys

from jepsen_smt.model import Op, Skeleton, Transaction
from jepsen_smt.harness import Observation
from jepsen_smt.inference import (
    check_rc, check_si, check_ser, check_strict_ser
)


PREDICATES = [
    ('all',), ('eq', 'v', 0), ('eq', 'v', 5), ('eq', 'v', 100),
    ('neq', 'v', 0), ('gt', 'v', 50), ('lt', 'v', 200),
    ('range', 'v', 50, 200), ('in_set', 'v', (5, 100)),
    ('eq', 'k', 0), ('range', 'k', 0, 2),
]


def random_skeleton(rng: random.Random):
    n_txs = rng.randint(1, 4)
    n_keys = rng.randint(1, 3)
    txs = []
    for tid in range(n_txs):
        n_ops = rng.randint(1, 3)
        ops = []
        for _ in range(n_ops):
            kind = rng.choice(["r", "w", "insert", "delete", "pr"])
            if kind == "r":
                ops.append(Op.r(rng.randint(0, n_keys + 2)))
            elif kind == "w":
                ops.append(Op.w(rng.randint(0, n_keys + 2),
                                rng.choice([0, 5, 100, 200])))
            elif kind == "insert":
                ops.append(Op.insert(rng.randint(0, n_keys + 5),
                                     rng.choice([0, 5, 100])))
            elif kind == "delete":
                ops.append(Op.delete(rng.randint(0, n_keys + 2)))
            else:
                ops.append(Op.pr(rng.choice(PREDICATES)))
        txs.append(Transaction(tid, ops))
    return Skeleton(txs, n_keys=n_keys)


def random_observation(sk: Skeleton, rng: random.Random):
    obs = Observation(skeleton=sk, sut="lattice-prop")
    n = sk.n_txns
    obs.aborted = {tid: rng.random() < 0.1 for tid in range(n)}
    obs.start_ns = {tid: tid * 2 for tid in range(n)}
    obs.commit_ns = {tid: tid * 2 + 1 for tid in range(n)}
    for tid, txn in enumerate(sk.transactions):
        if obs.aborted[tid]:
            continue
        for op_idx, op in enumerate(txn.ops):
            if op.kind.value == "r":
                if rng.random() < 0.7:
                    obs.reads[(tid, op_idx)] = rng.choice([0, 5, 100, None, -1, 200])
            elif op.kind.value == "pr":
                if rng.random() < 0.7:
                    n_rows = rng.randint(0, 4)
                    rows = []
                    for _ in range(n_rows):
                        k = rng.randint(0, sk.n_keys + 5)
                        v = rng.choice([0, 5, 100, 200, -1])
                        rows.append((k, v))
                    obs.predicate_reads[(tid, op_idx)] = rows
    return obs


def check_lattice(obs: Observation, timeout_ms: int = 2000):
    """Return (rc, si, ser, sser) booleans."""
    rc, _ = check_rc(obs, timeout_ms=timeout_ms)
    si, _ = check_si(obs, timeout_ms=timeout_ms)
    ser, _ = check_ser(obs, timeout_ms=timeout_ms)
    sser, _ = check_strict_ser(obs, timeout_ms=timeout_ms)
    return rc, si, ser, sser


def main(n: int, seeds: list[int]):
    total = 0
    inversions = []
    for seed in seeds:
        rng = random.Random(seed)
        for i in range(n):
            sk = random_skeleton(rng)
            obs = random_observation(sk, rng)
            try:
                rc, si, ser, sser = check_lattice(obs)
            except Exception as e:  # noqa: BLE001
                # Encoder error — skip but report
                print(f"  seed={seed} i={i} encoder error: {e}")
                continue
            total += 1
            # Lattice: strict-SER ⊆ SER ⊆ SI ⊆ RC
            # i.e. if a stronger model accepts, every weaker model must accept.
            if (sser and not ser) or (ser and not si) or (si and not rc):
                inversions.append({
                    "seed": seed, "i": i,
                    "rc": rc, "si": si, "ser": ser, "sser": sser,
                    "obs": obs,
                })
    print(f"total: {total}, inversions: {len(inversions)}")
    if inversions:
        print("First 3 inversions:")
        for inv in inversions[:3]:
            print(f"  seed={inv['seed']} i={inv['i']} "
                  f"rc={inv['rc']} si={inv['si']} ser={inv['ser']} "
                  f"sser={inv['sser']}")
            print(f"  skeleton.n_keys={inv['obs'].skeleton.n_keys}")
            print(f"  ops: {[(t.tid, [(o.kind.value, o.key, o.value, o.predicate) for o in t.ops]) for t in inv['obs'].skeleton.transactions]}")
            print(f"  reads: {inv['obs'].reads}")
            print(f"  predicate_reads: {inv['obs'].predicate_reads}")
            print(f"  aborted: {inv['obs'].aborted}")
        return 1
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("-n", type=int, default=200)
    ap.add_argument("--seeds", type=int, nargs="+", default=[1, 2, 3, 4, 5])
    a = ap.parse_args()
    sys.exit(main(a.n, a.seeds))
