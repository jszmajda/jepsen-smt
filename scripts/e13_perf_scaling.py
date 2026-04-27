"""Performance scaling: E13 vs Elle batch on histories of increasing size.

Generates histories with N transactions × 4 ops each (mix of point
reads and writes), runs both classifiers, measures latency.
"""
from __future__ import annotations
import random, sys, time

from jepsen_smt.campaign import symbolic_witness_skeleton, _hash_skeleton
from jepsen_smt.harness import run_postgres
from jepsen_smt.elle_bridge import classify_batch
from jepsen_smt.inference import classify as e13_classify


def gen_corpus(n_txns: int, count: int, seed: int):
    """Build `count` distinct histories of `n_txns` transactions each."""
    rng = random.Random(seed)
    obs_list = []
    seen_hashes = set()
    targets = ["write-skew", "g2-item"]
    attempts = 0
    while len(obs_list) < count and attempts < count * 5:
        attempts += 1
        out = symbolic_witness_skeleton(rng, target=targets[rng.randrange(2)],
                                        n_txns=2)
        if out is None:
            continue
        sk, _, _ = out
        # If we want larger histories, replicate the skeleton's pattern
        # to n_txns. Simplest: pad with disjoint-key extra txs that
        # don't interact.
        if n_txns > 2:
            from jepsen_smt.model import Op, Skeleton, Transaction
            extras = []
            for i in range(2, n_txns):
                extras.append(Transaction(i, [Op.r((i + 4) % 10),
                                              Op.w((i + 4) % 10, 100 + i)]))
            sk = Skeleton(transactions=list(sk.transactions) + extras,
                          n_keys=max(sk.n_keys, 10))
        h = _hash_skeleton(sk)
        if h in seen_hashes:
            continue
        seen_hashes.add(h)
        obs = run_postgres(sk, isolation="REPEATABLE READ")
        obs_list.append(obs)
    return obs_list


def main():
    sizes = [2, 5, 10, 20]
    n_per = 5
    for n_txns in sizes:
        print(f"\n--- {n_txns}-tx histories, n={n_per} ---")
        obs_list = gen_corpus(n_txns, n_per, seed=42 + n_txns)

        t = time.perf_counter()
        e13_results = [e13_classify(o) for o in obs_list]
        e13_t = time.perf_counter() - t

        t = time.perf_counter()
        elle_results = classify_batch(obs_list, timeout_s=600.0)
        elle_t = time.perf_counter() - t

        e13_per = e13_t * 1000 / max(len(obs_list), 1)
        elle_per = elle_t * 1000 / max(len(obs_list), 1)
        speedup = elle_t / max(e13_t, 1e-6)
        print(f"  E13:  {e13_t*1000:7.1f} ms total  ({e13_per:6.2f} ms/case)")
        print(f"  Elle: {elle_t*1000:7.1f} ms total  ({elle_per:6.2f} ms/case)")
        print(f"  speedup: {speedup:.0f}x raw")
    return 0


if __name__ == "__main__":
    sys.exit(main())
