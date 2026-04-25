"""P4 fast-fail probe: antichain width vs anomaly rate.

Hand-build skeletons of varying intrinsic concurrency. For each, run
the harness against PG REPEATABLE READ and measure (a) the antichain
width of the executed schedule (proxy: number of transactions that
were in-flight simultaneously at any point) and (b) whether the run
classified as anomalous. Compute Spearman rank correlation.

Per PLAN.md, kills E6 if rank correlation has wrong sign or sits at 0:
the "max concurrency = max stress" hypothesis was wrong on this domain.

Note: For our harness all txs are in-flight simultaneously (BEGIN-all
then COMMIT-all), so antichain width = n_txns. The probe therefore
varies n_txns rather than scheduling subtlety.
"""

from __future__ import annotations

import argparse
import sys

from jepsen_smt.harness import run_postgres
from jepsen_smt.model import Op, Skeleton, Transaction
from jepsen_smt.oracle import Verdict, classify


def make_skel(n_txns: int, n_keys: int = 2) -> Skeleton:
    """Build a write-skew-shaped skeleton with n_txns each reading both
    keys and writing one. With n_txns >= 3 multiple anti-deps form."""
    txns = []
    for tid in range(n_txns):
        wkey = tid % n_keys
        ops = [Op.r(0), Op.r(1), Op.w(wkey, 100 + tid * 100)]
        txns.append(Transaction(tid, ops))
    return Skeleton(transactions=txns, n_keys=n_keys)


def make_disjoint_skel(n_txns: int) -> Skeleton:
    """Disjoint-keys skeleton — no anti-deps possible, so concurrency
    shouldn't matter. Acts as the low-anomaly baseline."""
    txns = []
    for tid in range(n_txns):
        ops = [Op.r(tid), Op.w(tid, 100 + tid * 100)]
        txns.append(Transaction(tid, ops))
    return Skeleton(transactions=txns, n_keys=n_txns)


def spearman(xs: list[float], ys: list[float]) -> float:
    """Simple Spearman rank correlation."""
    if len(xs) < 2:
        return 0.0
    rx = sorted(range(len(xs)), key=lambda i: xs[i])
    ry = sorted(range(len(ys)), key=lambda i: ys[i])
    rank_x = [0] * len(xs)
    rank_y = [0] * len(ys)
    for rank, idx in enumerate(rx):
        rank_x[idx] = rank
    for rank, idx in enumerate(ry):
        rank_y[idx] = rank
    n = len(xs)
    mean = (n - 1) / 2
    num = sum((rank_x[i] - mean) * (rank_y[i] - mean) for i in range(n))
    den_x = sum((rank_x[i] - mean) ** 2 for i in range(n)) ** 0.5
    den_y = sum((rank_y[i] - mean) ** 2 for i in range(n)) ** 0.5
    if den_x * den_y == 0:
        return 0.0
    return num / (den_x * den_y)


def main(seed: int) -> int:
    print("P4 probe: antichain width vs anomaly rate")
    cases = [
        ("anti-dep-2tx", make_skel(2)),
        ("anti-dep-3tx", make_skel(3)),
        ("anti-dep-4tx", make_skel(4)),
        ("anti-dep-5tx", make_skel(5)),
        ("disjoint-2tx", make_disjoint_skel(2)),
        ("disjoint-3tx", make_disjoint_skel(3)),
        ("disjoint-4tx", make_disjoint_skel(4)),
        ("disjoint-5tx", make_disjoint_skel(5)),
    ]
    widths: list[float] = []
    anomaly_flags: list[float] = []
    print()
    for label, sk in cases:
        # Run 5 times each since results can be variable depending on PG scheduling
        anomaly_count = 0
        runs = 5
        for _ in range(runs):
            obs = run_postgres(sk, isolation="REPEATABLE READ")
            v = classify(obs)
            if v.verdict not in (Verdict.LEGAL_SI, Verdict.AMBIGUOUS,
                                 Verdict.AMBIGUOUS_FAILED):
                anomaly_count += 1
        rate = anomaly_count / runs
        # Width proxy: n_txns (all txs are in flight simultaneously)
        width = sk.n_txns
        widths.append(width)
        anomaly_flags.append(rate)
        print(f"  {label:20s}  width={width}  anomaly_rate={rate:.0%} ({anomaly_count}/{runs})")

    rho = spearman(widths, anomaly_flags)
    print(f"\n  Spearman rank correlation (width, anomaly_rate): {rho:+.3f}")
    print(f"\n=== Verdict ===")
    if rho <= 0.0:
        print(f"  KILLS E6: correlation is {rho:+.3f}, wrong-sign or zero.")
        return 1
    if rho < 0.3:
        print(f"  KILLS E6: correlation {rho:+.3f} below pre-registered 0.3 threshold.")
        return 1
    print(f"  PASSES: correlation {rho:+.3f} > 0.3 threshold; antichain width "
          f"is meaningfully correlated with anomaly rate.")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=42)
    a = ap.parse_args()
    sys.exit(main(a.seed))
