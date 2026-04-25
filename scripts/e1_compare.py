"""E1 minimal: random vs SMT-guided generation, hit rate per SUT.

Generates N skeletons via each method. Each skeleton is run against
SQLite SERIALIZABLE (negative control), PostgreSQL REPEATABLE READ
(positive SUT, = SI), and PostgreSQL SERIALIZABLE (SSI, second
negative). Hit-rate ratio computed for each SUT × method.

Strong criterion: SMT-guided ≥ 2× random hit rate on PG REPEATABLE READ.
"""

from __future__ import annotations

import argparse
import random
import sys
import time
from pathlib import Path

from jepsen_smt.campaign import (
    CampaignConfig, hit_rate, random_skeleton, run_campaign, witness_skeleton,
)
from jepsen_smt.harness import run_postgres, run_sqlite


SUTS = [
    ("sqlite-serializable",     run_sqlite,   {}),
    ("postgres-repeatable-read", run_postgres, {"isolation": "REPEATABLE READ"}),
    ("postgres-serializable",    run_postgres, {"isolation": "SERIALIZABLE"}),
]


def main(n: int, seed: int, outdir: Path) -> int:
    ts = time.strftime("%Y%m%d-%H%M%S")
    rand_path = outdir / f"e1-random-{ts}.jsonl"
    smt_path = outdir / f"e1-smt-{ts}.jsonl"

    print(f"E1 minimal: n={n} per method, seed={seed}")

    print("\n→ Random campaign")
    rcfg = CampaignConfig(experiment="E1", gen_method="random", n_skeletons=n,
                          suts=SUTS, output_path=rand_path, seed=seed)
    rrecs = run_campaign(rcfg, generator=lambda r: random_skeleton(r))

    print("→ SMT-witness campaign (rotates write-skew / g2-item)")
    targets = ["write-skew", "g2-item"]
    def smt_gen(r):
        t = targets[r.randrange(len(targets))]
        return witness_skeleton(r, target=t)
    scfg = CampaignConfig(experiment="E1", gen_method="smt-witness", n_skeletons=n,
                          suts=SUTS, output_path=smt_path, seed=seed,
                          target_anomaly=None)
    srecs = run_campaign(scfg, generator=smt_gen)

    print("\n=== Hit-rate summary ===")
    print(f"{'SUT':32} {'random':>14} {'smt-witness':>14} {'ratio':>8}")
    for sut_label, _, _ in SUTS:
        rh, rt = hit_rate(rrecs, sut_label)
        sh, st = hit_rate(srecs, sut_label)
        rate_r = rh / rt if rt else 0.0
        rate_s = sh / st if st else 0.0
        ratio = (rate_s / rate_r) if rate_r > 0 else float("inf") if rate_s > 0 else 0.0
        ratio_str = f"{ratio:.2f}x" if ratio != float("inf") else "∞"
        print(f"{sut_label:32} {rh}/{rt} ({rate_r:.0%})  {sh}/{st} ({rate_s:.0%})  {ratio_str:>8}")

    print(f"\nrun records: {rand_path}, {smt_path}")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("-n", type=int, default=20, help="skeletons per method")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--outdir", type=Path, default=Path("runs/e1"))
    a = ap.parse_args()
    sys.exit(main(a.n, a.seed, a.outdir))
