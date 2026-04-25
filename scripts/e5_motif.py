"""E5 minimal: motif coverage — does targeting *specific* anomaly classes
buy us coverage that random/general fuzzing misses?

For each anomaly motif we know how to encode (write-skew, G2-item),
we run an SMT-guided witness campaign that targets *only that motif*,
plus a random-baseline campaign for comparison. Per-motif hit rate
shows whether the targeting helps.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from jepsen_smt.campaign import (
    CampaignConfig, hit_rate, random_skeleton, run_campaign, witness_skeleton,
)
from jepsen_smt.harness import run_postgres, run_sqlite


SUTS = [
    ("sqlite-serializable",      run_sqlite,   {}),
    ("postgres-repeatable-read", run_postgres, {"isolation": "REPEATABLE READ"}),
    ("postgres-serializable",    run_postgres, {"isolation": "SERIALIZABLE"}),
]

MOTIFS = ["write-skew", "g2-item"]


def main(n: int, seed: int, outdir: Path) -> int:
    ts = time.strftime("%Y%m%d-%H%M%S")
    print(f"E5 motif coverage: n={n} per motif, seed={seed}")

    # Random baseline
    rand_path = outdir / f"e5-random-{ts}.jsonl"
    rcfg = CampaignConfig(experiment="E5", gen_method="random",
                          n_skeletons=n, suts=SUTS,
                          output_path=rand_path, seed=seed)
    print("→ Random baseline")
    rrecs = run_campaign(rcfg, generator=lambda r: random_skeleton(r))

    # Per-motif targeted campaigns
    motif_recs = {}
    for motif in MOTIFS:
        path = outdir / f"e5-{motif}-{ts}.jsonl"
        cfg = CampaignConfig(experiment="E5", gen_method=f"smt-witness-{motif}",
                             n_skeletons=n, suts=SUTS, output_path=path,
                             seed=seed, target_anomaly=motif)
        print(f"→ SMT-targeted: {motif}")
        motif_recs[motif] = run_campaign(
            cfg, generator=lambda r, m=motif: witness_skeleton(r, target=m))

    print("\n=== Motif × SUT hit-rate matrix (PG REPEATABLE READ) ===")
    print(f"{'method':30} {'write-skew':>15} {'g2-item':>15} {'any':>8}")
    sut = "postgres-repeatable-read"
    for label, recs in [("random", rrecs)] + [(f"smt-{m}", motif_recs[m]) for m in MOTIFS]:
        ws_h, ws_t = hit_rate(recs, sut, anomaly="write-skew")
        g2_h, g2_t = hit_rate(recs, sut, anomaly="g2-item")
        any_h, any_t = hit_rate(recs, sut)
        print(f"{label:30} {ws_h}/{ws_t} ({(ws_h/ws_t if ws_t else 0):.0%})"
              f"   {g2_h}/{g2_t} ({(g2_h/g2_t if g2_t else 0):.0%})"
              f"  {any_h}/{any_t}")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("-n", type=int, default=15, help="skeletons per motif")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--outdir", type=Path, default=Path("runs/e5"))
    a = ap.parse_args()
    sys.exit(main(a.n, a.seed, a.outdir))
