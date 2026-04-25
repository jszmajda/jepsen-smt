"""P3 fast-fail probe: locality clustering on history-space.

Take "close to boundary" skeletons (anomaly witnesses produced by the
SMT-witness generator) and "far from boundary" skeletons (random ones
that are not anomaly witnesses). Generate 20 single-mutation neighbors
for each. Measure the fraction of neighbors that are themselves
anomaly witnesses.

Clustering hypothesis: P(neighbor anomalous | center near boundary)
should be much higher than P(neighbor anomalous | center far). If the
two probabilities are within 2x, the boundary is rugged — local search
(E3) and MCMC (E4) will not benefit from locality reuse.
"""

from __future__ import annotations

import argparse
import random
import sys
from typing import Optional

import z3

from jepsen_smt.campaign import (
    random_skeleton, witness_skeleton,
)
from jepsen_smt.model import (
    Op, OpKind, SIEncoding, Skeleton, Transaction, write_skew, g2_item,
)


def is_anomaly_witness(sk: Skeleton, timeout_ms: int = 1000) -> bool:
    """True if write-skew or g2-item is satisfiable under SI for sk."""
    for predicate in (write_skew, g2_item):
        enc = SIEncoding.build(sk)
        enc.solver.set("timeout", timeout_ms)
        enc.solver.add(predicate(enc))
        if enc.solver.check() == z3.sat:
            return True
    return False


def mutate(sk: Skeleton, rng: random.Random) -> Skeleton:
    """Return a copy of sk with one op mutated."""
    txns: list[Transaction] = []
    for t in sk.transactions:
        txns.append(Transaction(t.tid, list(t.ops)))
    new_sk = Skeleton(transactions=txns, n_keys=sk.n_keys)

    # Pick a random op to mutate
    flat = [(t.tid, j) for t in new_sk.transactions for j in range(len(t.ops))]
    if not flat:
        return new_sk
    tid, j = rng.choice(flat)
    op = new_sk.transactions[tid].ops[j]
    mutation_kind = rng.choice(["flip_kind", "shift_key"])
    if mutation_kind == "flip_kind":
        if op.kind == OpKind.READ:
            new_op = Op.w(op.key, 100 + tid * 100)
        else:
            new_op = Op.r(op.key)
    else:
        new_key = (op.key + 1) % sk.n_keys
        if op.kind == OpKind.READ:
            new_op = Op.r(new_key)
        else:
            new_op = Op.w(new_key, op.value)
    new_sk.transactions[tid].ops[j] = new_op
    return new_sk


def neighbor_anomaly_rate(sk: Skeleton, n: int, rng: random.Random) -> float:
    hits = 0
    for _ in range(n):
        m = mutate(sk, rng)
        if is_anomaly_witness(m):
            hits += 1
    return hits / n if n else 0.0


def main(n_centers: int, n_neighbors: int, seed: int) -> int:
    rng = random.Random(seed)
    print(f"P3 probe: locality clustering "
          f"({n_centers} centers/group, {n_neighbors} neighbors/center)")

    # Close-to-boundary: SMT-witness skeletons (known to be anomaly-shaped).
    print("\nGenerating close-to-boundary centers (SMT-witness)...")
    close_centers: list[Skeleton] = []
    while len(close_centers) < n_centers:
        out = witness_skeleton(rng, target=rng.choice(["write-skew", "g2-item"]))
        if out is None:
            continue
        sk, _, _ = out
        if is_anomaly_witness(sk):
            close_centers.append(sk)

    # Far-from-boundary: random skeletons that are NOT anomaly witnesses.
    print("Generating far-from-boundary centers (random non-witnesses)...")
    far_centers: list[Skeleton] = []
    attempts = 0
    while len(far_centers) < n_centers and attempts < 200:
        attempts += 1
        sk = random_skeleton(rng)
        if not is_anomaly_witness(sk):
            far_centers.append(sk)

    if len(far_centers) < n_centers:
        print(f"  Could not find {n_centers} far centers in {attempts} attempts; "
              f"using {len(far_centers)}")

    print(f"\nMeasuring neighbor-anomaly rates ({n_neighbors} neighbors per center)...")
    close_rates = [neighbor_anomaly_rate(c, n_neighbors, rng) for c in close_centers]
    far_rates = [neighbor_anomaly_rate(c, n_neighbors, rng) for c in far_centers]

    p_close = sum(close_rates) / len(close_rates) if close_rates else 0.0
    p_far = sum(far_rates) / len(far_rates) if far_rates else 0.0

    print(f"\n  close (boundary) centers: P(neighbor anomalous) = {p_close:.2%}")
    print(f"    per-center rates: {[f'{r:.0%}' for r in close_rates]}")
    print(f"  far  (non-witness) centers: P(neighbor anomalous) = {p_far:.2%}")
    print(f"    per-center rates: {[f'{r:.0%}' for r in far_rates]}")

    if p_far == 0:
        ratio = float("inf") if p_close > 0 else 0.0
    else:
        ratio = p_close / p_far

    print(f"\n  P_close / P_far ratio: {ratio:.2f}x")

    print("\n=== Verdict ===")
    if ratio < 2.0:
        print(f"  KILLS E3+E4: ratio {ratio:.2f}x is below the 2x threshold.")
        print(f"  Boundary is rugged; locality reuse won't pay.")
        return 1
    print(f"  PASSES: ratio {ratio:.2f}x is above the 2x threshold.")
    print(f"  Boundary is locally clustered; E3 (tracer-bullet) and E4 (MCMC) viable.")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--centers", type=int, default=5)
    ap.add_argument("--neighbors", type=int, default=20)
    ap.add_argument("--seed", type=int, default=42)
    a = ap.parse_args()
    sys.exit(main(a.centers, a.neighbors, a.seed))
