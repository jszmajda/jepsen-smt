"""E13 OOR-canonicalization differential property test.

Per RED_TEAM_E13_ROUND12 finding: the lattice property test catches
inversion-shaped bugs but is structurally blind to *uniform-inflation*
bugs (where all four encoders accept where they should reject — no
inclusion violation).

The round-12 bug had the shape: an out-of-range (OOR) key that some
*other* tx INSERTs is invisible to the reader's predicate-read per-key
loop, because the iteration domain `range(n_keys) ∪ observed ∪
own-touched` omitted cross-tx-touched keys. The fix added cross-tx
keys to the universe.

Strategy: generate a skeleton over a "wide" key range — every key
in [0, max_key]. The IN-RANGE form has n_keys = max_key + 1 (all keys
in range); the OOR form has n_keys = 1 (only key 0 is in range, and
all keys >= 1 are OOR). To make the OOR form semantically equivalent
to the in-range form, we ensure every key in [1, max_key] is INSERTed
by *some* tx in the skeleton. Under that constraint, no key is
"initially-populated by virtue of being in range(n_keys)" — every
non-zero key requires an explicit INSERT to come into existence in
either form.

The two forms must produce identical verdicts at every level.
A mismatch is a uniform-inflation bug (the per-key iteration domain
in the encoder treats keys differently based on whether they sit in
range(n_keys), even when their semantic role is identical).
"""
from __future__ import annotations
import argparse, random, sys

from jepsen_smt.model import Op, OpKind, Skeleton, Transaction
from jepsen_smt.harness import Observation
from jepsen_smt.inference import (
    check_rc, check_si, check_ser, check_strict_ser
)


# Predicates over 'v' only — predicates over 'k' would couple to key
# membership in the in-range vs OOR partition.
PREDICATES_V_ONLY = [
    ('all',), ('eq', 'v', 0), ('eq', 'v', 5), ('eq', 'v', 100),
    ('neq', 'v', 0), ('gt', 'v', 50), ('lt', 'v', 200),
    ('range', 'v', 50, 200), ('in_set', 'v', (5, 100)),
]


def random_skeleton_pair(rng: random.Random):
    """Generate (sk_in_range, sk_oor) pair sharing all ops, differing
    only in n_keys. We ensure every key >= 1 has an INSERT by some tx,
    so semantics are preserved across both formulations."""
    n_txs = rng.randint(2, 4)
    max_key = rng.randint(2, 5)  # keys are [0, max_key]
    # First, decide which tx INSERTs each non-zero key. Every key in
    # [1, max_key] must be INSERTed by exactly one tx in some op.
    insert_assignments = {}  # key -> (tid, value)
    for k in range(1, max_key + 1):
        insert_tid = rng.randint(0, n_txs - 1)
        insert_v = rng.choice([0, 5, 100])
        insert_assignments[k] = (insert_tid, insert_v)
    # Generate per-tx op streams. Each tx that owns INSERTs for some
    # keys emits them at random positions in its op stream.
    txs_ops = [[] for _ in range(n_txs)]
    # Add the mandatory INSERTs first (for predictability) at random pos.
    for k, (tid, v) in insert_assignments.items():
        txs_ops[tid].append(Op.insert(k, v))
    # Now add random additional ops.
    for tid in range(n_txs):
        n_extra = rng.randint(0, 3)
        for _ in range(n_extra):
            kind = rng.choice(["r", "w", "delete", "pr"])
            if kind == "r":
                txs_ops[tid].append(Op.r(rng.randint(0, max_key)))
            elif kind == "w":
                txs_ops[tid].append(Op.w(
                    rng.randint(0, max_key),
                    rng.choice([0, 5, 100, 200])))
            elif kind == "delete":
                txs_ops[tid].append(Op.delete(rng.randint(0, max_key)))
            else:
                txs_ops[tid].append(
                    Op.pr(rng.choice(PREDICATES_V_ONLY)))
        rng.shuffle(txs_ops[tid])
    transactions = [Transaction(tid, ops) for tid, ops in enumerate(txs_ops)]
    sk_in_range = Skeleton(list(transactions), n_keys=max_key + 1)
    sk_oor = Skeleton(list(transactions), n_keys=1)
    return sk_in_range, sk_oor


def random_observation(sk: Skeleton, rng: random.Random, max_key: int):
    obs = Observation(skeleton=sk, sut="canon-prop")
    n = sk.n_txns
    obs.aborted = {tid: rng.random() < 0.1 for tid in range(n)}
    obs.start_ns = {tid: tid * 2 for tid in range(n)}
    obs.commit_ns = {tid: tid * 2 + 1 for tid in range(n)}
    for tid, txn in enumerate(sk.transactions):
        if obs.aborted[tid]:
            continue
        for op_idx, op in enumerate(txn.ops):
            if op.kind == OpKind.READ:
                if rng.random() < 0.7:
                    obs.reads[(tid, op_idx)] = rng.choice(
                        [0, 5, 100, None, 200])
            elif op.kind == OpKind.PREDICATE_READ:
                if rng.random() < 0.7:
                    n_rows = rng.randint(0, 3)
                    rows = []
                    for _ in range(n_rows):
                        k = rng.randint(0, max_key)
                        v = rng.choice([0, 5, 100, 200])
                        rows.append((k, v))
                    obs.predicate_reads[(tid, op_idx)] = rows
    return obs


def share_observation(obs: Observation, new_sk: Skeleton):
    """Build a new Observation pointing at new_sk but with the same
    reads/predicate_reads/aborted/start_ns/commit_ns. Used to mirror
    one obs across the in-range/OOR skeleton pair."""
    obs2 = Observation(skeleton=new_sk, sut=obs.sut + "-mirrored")
    obs2.aborted = dict(obs.aborted)
    obs2.start_ns = dict(obs.start_ns)
    obs2.commit_ns = dict(obs.commit_ns)
    obs2.reads = dict(obs.reads)
    obs2.predicate_reads = {k: list(v) for k, v in obs.predicate_reads.items()}
    return obs2


def check_lattice(obs: Observation, timeout_ms: int = 2000):
    rc, _ = check_rc(obs, timeout_ms=timeout_ms)
    si, _ = check_si(obs, timeout_ms=timeout_ms)
    ser, _ = check_ser(obs, timeout_ms=timeout_ms)
    sser, _ = check_strict_ser(obs, timeout_ms=timeout_ms)
    return (rc, si, ser, sser)


def main(n: int, seeds: list[int]):
    total = 0
    differentials = []
    for seed in seeds:
        rng = random.Random(seed)
        for i in range(n):
            sk_in, sk_oor = random_skeleton_pair(rng)
            max_key = sk_in.n_keys - 1
            obs_in = random_observation(sk_in, rng, max_key)
            obs_oor = share_observation(obs_in, sk_oor)
            try:
                v_in = check_lattice(obs_in)
                v_oor = check_lattice(obs_oor)
            except Exception as e:  # noqa: BLE001
                print(f"  seed={seed} i={i} encoder error: {e}")
                continue
            total += 1
            if v_in != v_oor:
                differentials.append({
                    "seed": seed, "i": i,
                    "in_range": v_in, "oor": v_oor,
                    "obs_in": obs_in, "obs_oor": obs_oor,
                })
    print(f"total: {total}, differentials: {len(differentials)}")
    if differentials:
        print("First 3 differentials:")
        for d in differentials[:3]:
            print(f"  seed={d['seed']} i={d['i']} "
                  f"in_range={d['in_range']} oor={d['oor']}")
            print(f"  in.n_keys={d['obs_in'].skeleton.n_keys}, "
                  f"oor.n_keys={d['obs_oor'].skeleton.n_keys}")
            print(f"  ops: {[(t.tid, [(o.kind.value, o.key, o.value, o.predicate) for o in t.ops]) for t in d['obs_in'].skeleton.transactions]}")
            print(f"  reads: {d['obs_in'].reads}")
            print(f"  predicate_reads: {d['obs_in'].predicate_reads}")
            print(f"  aborted: {d['obs_in'].aborted}")
        return 1
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("-n", type=int, default=200)
    ap.add_argument("--seeds", type=int, nargs="+", default=[1, 2, 3, 4, 5])
    a = ap.parse_args()
    sys.exit(main(a.n, a.seeds))
