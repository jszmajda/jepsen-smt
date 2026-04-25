"""E9 minimal: bounded saturation via Z3 blocking-clause enumeration.

For a fixed small skeleton, enumerate all distinct SI-legal models by
asking Z3 repeatedly with a blocking clause that excludes prior
solutions. Then count, per anomaly predicate, how many of those models
exhibit the anomaly. The ratio is the analytic ceiling — the maximum
hit rate any generator can achieve on this skeleton.

We do NOT use ApproxMC for the L5 minimal — Z3-with-blocking-clauses
gives us exact counts on toy skeletons, which is enough.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import z3

from jepsen_smt.model import (
    Op, SIEncoding, Skeleton, Transaction, extract_history, g2_item, write_skew,
)


SKELETONS = {
    "write-skew-canonical": Skeleton(
        transactions=[
            Transaction(0, [Op.r(0), Op.r(1), Op.w(1, 100)]),
            Transaction(1, [Op.r(0), Op.r(1), Op.w(0, 200)]),
        ],
        n_keys=2,
    ),
    "g2-item-canonical": Skeleton(
        transactions=[
            Transaction(0, [Op.r(0), Op.w(1, 100)]),
            Transaction(1, [Op.r(1), Op.w(0, 200)]),
        ],
        n_keys=2,
    ),
    "single-tx-no-anomaly": Skeleton(
        transactions=[Transaction(0, [Op.r(0), Op.w(0, 100)])],
        n_keys=1,
    ),
}


def enumerate_models(sk: Skeleton, limit: int = 200) -> list:
    enc = SIEncoding.build(sk)
    enc.solver.set("timeout", 5000)
    models = []
    while len(models) < limit:
        if enc.solver.check() != z3.sat:
            break
        m = enc.solver.model()
        # Capture key model values
        block = []
        snap = {}
        for i in range(sk.n_txns):
            sv = m[enc.start_ts[i]]; cv = m[enc.commit_ts[i]]
            snap[f"start_{i}"] = sv.as_long()
            snap[f"commit_{i}"] = cv.as_long()
            block.append(enc.start_ts[i] != sv)
            block.append(enc.commit_ts[i] != cv)
        for k, var in enc.reads_from.items():
            rv = m[var]
            snap[f"rf_{k[0]}_{k[1]}"] = rv.as_long()
            block.append(var != rv)
        models.append(snap)
        enc.solver.add(z3.Or(*block))
    return models


def count_with_predicate(sk: Skeleton, pred_fn, limit: int = 200) -> tuple[int, int]:
    """Counts (legal_total, with_predicate) by re-enumerating with predicate asserted."""
    # legal total
    legal_count = 0
    enc = SIEncoding.build(sk)
    while legal_count < limit:
        if enc.solver.check() != z3.sat:
            break
        m = enc.solver.model()
        legal_count += 1
        block = []
        for i in range(sk.n_txns):
            block.append(enc.start_ts[i] != m[enc.start_ts[i]])
            block.append(enc.commit_ts[i] != m[enc.commit_ts[i]])
        for var in enc.reads_from.values():
            block.append(var != m[var])
        enc.solver.add(z3.Or(*block))
    # with predicate
    pred_count = 0
    enc2 = SIEncoding.build(sk)
    enc2.solver.add(pred_fn(enc2))
    while pred_count < limit:
        if enc2.solver.check() != z3.sat:
            break
        m = enc2.solver.model()
        pred_count += 1
        block = []
        for i in range(sk.n_txns):
            block.append(enc2.start_ts[i] != m[enc2.start_ts[i]])
            block.append(enc2.commit_ts[i] != m[enc2.commit_ts[i]])
        for var in enc2.reads_from.values():
            block.append(var != m[var])
        enc2.solver.add(z3.Or(*block))
    return legal_count, pred_count


def main(limit: int, outdir: Path) -> int:
    outdir.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y%m%d-%H%M%S")
    out_path = outdir / f"e9-counts-{ts}.json"
    summary = {}
    for name, sk in SKELETONS.items():
        t0 = time.perf_counter()
        legal, ws = count_with_predicate(sk, write_skew, limit=limit)
        _, g2 = count_with_predicate(sk, g2_item, limit=limit)
        elapsed = (time.perf_counter() - t0) * 1000.0
        ws_rate = ws / legal if legal else 0.0
        g2_rate = g2 / legal if legal else 0.0
        summary[name] = {
            "n_legal_models": legal,
            "n_write_skew_witnesses": ws,
            "n_g2_item_witnesses": g2,
            "ceiling_write_skew": round(ws_rate, 3),
            "ceiling_g2_item": round(g2_rate, 3),
            "elapsed_ms": round(elapsed, 2),
            "limit": limit,
            "limit_reached": legal == limit or ws == limit or g2 == limit,
        }
    out_path.write_text(json.dumps(summary, indent=2))

    print(f"\n=== Analytic ceilings (limit={limit}) ===")
    print(f"{'skeleton':30} {'legal':>8} {'WS':>6} {'WS%':>6} {'G2':>6} {'G2%':>6} {'ms':>8}")
    for name, s in summary.items():
        marker = "*" if s["limit_reached"] else " "
        print(f"{name:30} {s['n_legal_models']:>8}{marker} "
              f"{s['n_write_skew_witnesses']:>6} {int(s['ceiling_write_skew']*100):>5}% "
              f"{s['n_g2_item_witnesses']:>6} {int(s['ceiling_g2_item']*100):>5}% "
              f"{s['elapsed_ms']:>8.0f}")
    print(f"\n* = enumeration hit limit; counts are lower bounds")
    print(f"counts: {out_path}")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=100)
    ap.add_argument("--outdir", type=Path, default=Path("runs/e9"))
    a = ap.parse_args()
    sys.exit(main(a.limit, a.outdir))
