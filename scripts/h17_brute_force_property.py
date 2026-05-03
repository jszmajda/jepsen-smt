"""H17 brute-force-vs-encoder property test.

Per `docs/red-team/RED_TEAM_H17_FIX_R2.md` finding (Mutation 7):

  > 0 lattice inversions is not evidence of soundness. Uniform
  > over-strictness preserves monotonicity, so the property test
  > cannot detect this bug class. Add a different test if possible
  > (e.g. brute-force-vs-encoder agreement on small-N corpora that
  > include INSERT/DELETE).

This script generates random small-N (N ≤ 4 committed txs) histories
biased toward INSERT/DELETE workloads and reports two divergence
classes between the encoder and a vanilla brute-force schedule
enumerator:

  UNDER-STRICT: encoder accepts but brute-force rejects.
    BUG. The encoder admits an observation that vanilla SER (no
    H17 awareness) says no commit order can explain. Cannot be
    rationalized as cp-alignment, since cp is strictly stricter than
    vanilla SER on H17 shapes.

  OVER-STRICT: encoder rejects but brute-force accepts.
    INFORMATIONAL. The encoder is stricter than vanilla SER. This
    may be CORRECT (cp-aligned, the H17 fix doing its job rejecting
    no-op-DELETE escape orders that PG-SSI / cp would also reject)
    or it may indicate over-strictness that diverges from cp too.
    This category is not failed by default; investigate by hand /
    cross-validate against cp on suspect cases.

Run:
  PYTHONPATH=src .venv/bin/python scripts/h17_brute_force_property.py \
      -n 200 --seeds 1 2 3
"""
from __future__ import annotations

import argparse
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from jepsen_smt.harness import Observation
from jepsen_smt.inference import (
    DELETE_SENTINEL,
    check_ser,
    check_strict_ser,
    _is_initially_populated,
)
from jepsen_smt.model import Op, OpKind, Skeleton, Transaction, predicate_matches

# Reuse the brute-force enumerator already vetted against the H16 corpus.
# This is "vanilla SER" — it does NOT enforce cp's positional INSERT/DELETE
# pairing rule. It permits commit orders that would let a DELETE be a
# no-op against a not-yet-existing row even when real-time/process-order
# orders the inserter first.
from h16_counting_property import (  # noqa: E402
    brute_count_ser,
    brute_count_strict_ser,
)


# ---------- Random INSERT/DELETE-biased history generator ----------

VALUES = [10, 20, 50, 99, 100]


def _random_insertdelete_skeleton(rng: random.Random):
    """Generate a small skeleton with INSERT/DELETE/READ/WRITE ops on a
    small key space, no predicate-reads. Bias toward histories that
    stress the H17 fix: shared keys across txs, INSERT/DELETE/INSERT
    chains, intra-tx INSERT-then-DELETE. R4 (H18 fix): include pure-
    WRITE ops to also stress the H18 cross-tx pure-WRITE-on-insertable
    fix and bump N_LIMIT to 5 to expose 5-tx shapes (per
    RED_TEAM_H16_COUNTING_R3.md recommendation).
    """
    n_txs = rng.randint(2, 5)
    n_keys = rng.randint(1, 2)
    txs = []
    # Keys to pull from — all in [0, n_keys+1] to encourage cross-tx sharing.
    key_pool = list(range(n_keys + 2))
    for tid in range(n_txs):
        n_ops = rng.randint(1, 3)
        ops = []
        for _ in range(n_ops):
            kind = rng.choice([
                "insert", "insert", "delete", "r", "r", "intra_id",
                "write", "write",
            ])
            k = rng.choice(key_pool)
            if kind == "insert":
                ops.append(Op.insert(k, rng.choice(VALUES)))
            elif kind == "delete":
                ops.append(Op.delete(k))
            elif kind == "r":
                ops.append(Op.r(k))
            elif kind == "write":
                # pure WRITE: stress H18 cross-tx pure-WRITE-on-insertable
                ops.append(Op.w(k, rng.choice(VALUES)))
            elif kind == "intra_id":
                # intra-tx INSERT-then-DELETE: stress Probe 4b shape
                ops.append(Op.insert(k, rng.choice(VALUES)))
                ops.append(Op.delete(k))
        txs.append(Transaction(tid, ops))
    return Skeleton(txs, n_keys=n_keys)


def _simulate_observation(sk: Skeleton, rng: random.Random):
    """Pick a random commit-order (uniform over N!) and simulate. The
    resulting `obs` is guaranteed to be brute-force SER-acceptable by
    construction (some valid serial order exists).
    """
    obs = Observation(skeleton=sk, sut="h17-prop")
    n = sk.n_txns
    obs.aborted = {tid: False for tid in range(n)}
    obs.start_ns = {tid: tid * 2 for tid in range(n)}
    obs.commit_ns = {tid: tid * 2 + 1 for tid in range(n)}

    commit_order = list(range(n))
    rng.shuffle(commit_order)

    # Initial DB
    db = {}
    for k in range(sk.n_keys):
        if _is_initially_populated(sk, k):
            db[k] = 0

    snapshots = {}
    for tid in commit_order:
        snapshots[tid] = dict(db)
        for op in sk.transactions[tid].ops:
            if op.kind == OpKind.WRITE and op.key is not None:
                if op.key in db:
                    db[op.key] = op.value
            elif op.kind == OpKind.INSERT and op.key is not None:
                db[op.key] = op.value
            elif op.kind == OpKind.DELETE and op.key is not None:
                db.pop(op.key, None)

    # Replay each tx against its snapshot, recording its reads.
    for tid in range(n):
        snapshot = snapshots[tid]
        local = dict(snapshot)
        for op_idx, op in enumerate(sk.transactions[tid].ops):
            if op.kind == OpKind.READ:
                obs.reads[(tid, op_idx)] = local.get(op.key, None)
            elif op.kind == OpKind.WRITE and op.key is not None:
                if op.key in local:
                    local[op.key] = op.value
            elif op.kind == OpKind.INSERT and op.key is not None:
                local[op.key] = op.value
            elif op.kind == OpKind.DELETE and op.key is not None:
                local.pop(op.key, None)

    return obs, commit_order


def _adversarial_observation(sk: Skeleton, rng: random.Random):
    """Build an obs whose recorded reads come from an arbitrary
    permutation simulation, but with one or two reads MUTATED to
    produce values that may or may not be SER-realizable. This stresses
    the encoder/brute-force agreement on UNREALIZABLE observations.
    """
    obs, _ = _simulate_observation(sk, rng)
    # Mutate a single read with probability 0.5
    if obs.reads and rng.random() < 0.5:
        keys = list(obs.reads.keys())
        k = rng.choice(keys)
        # Flip to a different plausible value
        choices = [None, 0] + VALUES
        cur = obs.reads[k]
        choices = [c for c in choices if c != cur]
        obs.reads[k] = rng.choice(choices)
    return obs


# ---------- Property check ----------


def _check_one(obs: Observation, timeout_ms: int = 4000):
    """Return (encoder_ser, brute_ser, encoder_sser, brute_sser)."""
    enc_ser, _ = check_ser(obs, timeout_ms=timeout_ms)
    enc_sser, _ = check_strict_ser(obs, timeout_ms=timeout_ms)
    brute_ser = brute_count_ser(obs) > 0
    brute_sser = brute_count_strict_ser(obs) > 0
    return enc_ser, brute_ser, enc_sser, brute_sser


def main(n: int, seeds: list[int]):
    total = 0
    over_strict = []  # encoder rejects, vanilla brute accepts (informational —
                      # may be cp-aligned over vanilla; not a bug per se)
    under_strict = []  # encoder accepts, vanilla brute rejects (BUG — encoder
                       # admits something even vanilla SER says is impossible)
    for seed in seeds:
        rng = random.Random(seed)
        for i in range(n):
            sk = _random_insertdelete_skeleton(rng)
            # Mix realizable + adversarial
            if rng.random() < 0.5:
                obs, _ = _simulate_observation(sk, rng)
            else:
                obs = _adversarial_observation(sk, rng)
            try:
                enc_ser, brute_ser, enc_sser, brute_sser = _check_one(obs)
            except Exception as e:  # noqa: BLE001
                print(f"  seed={seed} i={i} encoder error: {e}")
                continue
            total += 1
            if (not enc_ser) and brute_ser:
                over_strict.append((seed, i, "ser", obs))
            if enc_ser and (not brute_ser):
                under_strict.append((seed, i, "ser", obs))
            if (not enc_sser) and brute_sser:
                over_strict.append((seed, i, "sser", obs))
            if enc_sser and (not brute_sser):
                under_strict.append((seed, i, "sser", obs))
    print(f"total: {total}")
    print(f"over-strict (encoder rejects but vanilla brute accepts): "
          f"{len(over_strict)} — informational (may be cp-aligned)")
    print(f"under-strict (encoder accepts but vanilla brute rejects): "
          f"{len(under_strict)} — BUG class")
    if under_strict:
        print("\nFirst 3 under-strict witnesses (BUG):")
        for (seed, i, level, obs) in under_strict[:3]:
            print(f"  seed={seed} i={i} level={level}")
            print(f"  ops: {[(t.tid, [(o.kind.value, o.key, o.value) for o in t.ops]) for t in obs.skeleton.transactions]}")
            print(f"  reads: {dict(obs.reads)}")
    if over_strict:
        print("\nFirst 3 over-strict witnesses (informational):")
        for (seed, i, level, obs) in over_strict[:3]:
            print(f"  seed={seed} i={i} level={level} n_keys={obs.skeleton.n_keys}")
            print(f"  ops: {[(t.tid, [(o.kind.value, o.key, o.value) for o in t.ops]) for t in obs.skeleton.transactions]}")
            print(f"  reads: {dict(obs.reads)}")
    return 0 if not under_strict else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("-n", type=int, default=200)
    ap.add_argument("--seeds", type=int, nargs="+", default=[1, 2, 3])
    a = ap.parse_args()
    sys.exit(main(a.n, a.seeds))
