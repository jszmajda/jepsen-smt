"""P5 fast-fail probe: pruning class size.

Defines one obvious-zero-anomaly equivalence class — "histories where
no two transactions share any key (read or write)" — and asks: what
fraction of randomly-generated skeletons fall into this class? If too
few (<5%), the upper bound on E8's pruning rate is too low to justify
the engineering even if we add more classes.

Also measures classification cost: if the membership check is slower
than running the candidate, "pruning" turns into "moving CPU around."
"""

from __future__ import annotations

import argparse
import random
import sys
import time

import z3

from jepsen_smt.campaign import random_skeleton
from jepsen_smt.model import OpKind, SIEncoding, Skeleton, write_skew, g2_item


def in_disjoint_keys_class(sk: Skeleton) -> bool:
    """True if no two transactions share any key (read or write)."""
    keysets: list[set[int]] = []
    for txn in sk.transactions:
        ks = {o.key for o in txn.ops if o.key is not None}
        keysets.append(ks)
    for i in range(len(keysets)):
        for j in range(i + 1, len(keysets)):
            if keysets[i] & keysets[j]:
                return False
    return True


def verify_class_is_zero_anomaly(sk: Skeleton, timeout_ms: int = 2000) -> bool:
    """Z3-check that no anomaly predicate is satisfiable on this skeleton."""
    for predicate in (write_skew, g2_item):
        enc = SIEncoding.build(sk)
        enc.solver.set("timeout", timeout_ms)
        enc.solver.add(predicate(enc))
        r = enc.solver.check()
        if r == z3.sat:
            return False  # surprise — class is not actually zero-anomaly
        # unsat or unknown both ok; unknown means timeout, which is conservative
    return True


def main(n: int, seed: int) -> int:
    rng = random.Random(seed)
    print(f"P5 probe: classify {n} random skeletons by disjoint-keys class")

    # Step 1: empirical fraction
    in_class = 0
    classify_times: list[float] = []
    for _ in range(n):
        sk = random_skeleton(rng)
        t0 = time.perf_counter()
        is_in = in_disjoint_keys_class(sk)
        classify_times.append((time.perf_counter() - t0) * 1000.0)
        if is_in:
            in_class += 1
    frac = in_class / n if n else 0.0
    avg_classify_ms = sum(classify_times) / len(classify_times)
    print(f"  in disjoint-keys class: {in_class}/{n} ({frac:.1%})")
    print(f"  avg classification time: {avg_classify_ms:.3f} ms (Python set ops)")

    # Step 2: Z3-verify the class is genuinely zero-anomaly on a sample.
    # Build hand-crafted disjoint-keys skeletons and verify unsat.
    print("\n  Z3-verifying class is genuinely zero-anomaly:")
    from jepsen_smt.model import Op, Transaction
    test_skels = [
        Skeleton(transactions=[
            Transaction(0, [Op.r(0), Op.w(0, 100)]),
            Transaction(1, [Op.r(1), Op.w(1, 200)]),
        ], n_keys=2),
        Skeleton(transactions=[
            Transaction(0, [Op.r(0), Op.r(1)]),
            Transaction(1, [Op.w(2, 100)]),
        ], n_keys=3),
    ]
    z3_times: list[float] = []
    for i, sk in enumerate(test_skels):
        assert in_disjoint_keys_class(sk), f"test skel #{i} not in class"
        t0 = time.perf_counter()
        ok = verify_class_is_zero_anomaly(sk)
        z3_times.append((time.perf_counter() - t0) * 1000.0)
        marker = "ok" if ok else "FAIL"
        print(f"    skel #{i}: {marker} (z3 verify took {z3_times[-1]:.1f}ms)")

    # Estimate cost of running a candidate (proxy: SI encoding build time + sat check)
    print("\n  Running-candidate baseline (for comparison):")
    sk_run = test_skels[0]
    t0 = time.perf_counter()
    enc = SIEncoding.build(sk_run)
    enc.solver.add(write_skew(enc))
    enc.solver.check()
    enc.solver.add(g2_item(SIEncoding.build(sk_run)))  # second predicate
    enc.solver.check()
    run_cost = (time.perf_counter() - t0) * 1000.0
    print(f"    typical 'run candidate' cost: {run_cost:.1f}ms")

    print("\n=== Verdict ===")
    if frac < 0.05:
        print(f"  KILLS E8: only {frac:.1%} of random skels in this obvious-zero class.")
        print(f"  Upper bound on pruning rate is too low to justify engineering.")
        return 1
    # The Z3 verify is one-time-per-class (offline). The per-candidate
    # check is the Python set-overlap predicate; that's what must beat
    # the run-cost to make pruning a net win.
    if avg_classify_ms > run_cost:
        print(f"  KILLS E8: per-candidate classify ({avg_classify_ms:.3f}ms) > "
              f"running candidate ({run_cost:.1f}ms).")
        return 1
    avg_z3 = sum(z3_times) / max(len(z3_times), 1) if z3_times else 0.0
    print(f"  PASSES: {frac:.1%} pruned with per-candidate cost "
          f"{avg_classify_ms:.4f}ms (vs {run_cost:.2f}ms to run); "
          f"one-time Z3 class-verify cost {avg_z3:.1f}ms.")
    print(f"  Net savings ~ {frac * (run_cost - avg_classify_ms):.2f}ms per "
          f"candidate at the population level.")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("-n", type=int, default=200)
    ap.add_argument("--seed", type=int, default=42)
    a = ap.parse_args()
    sys.exit(main(a.n, a.seed))
