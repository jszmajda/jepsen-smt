"""E1 (post-red-team): hit rates across four generation methods.

Three baselines + one genuinely SMT-driven generator:

- *uniform-random*: every op is uniformly chosen from {read, write} ×
  [0, n_keys). Most don't have any anomaly-witnessing structure.
- *smart-random*: each tx has 2 reads and 1 write but key choices are
  uniformly random. A baseline aware of structure but not of motif.
- *template-witness*: structural template (write-skew or g2-item)
  fills in keys via a small Z3 problem; this is the original
  generator, kept for comparison.
- *symbolic-witness*: op kinds AND keys are symbolic Z3 variables;
  Z3 picks them subject to structural witness constraints. This is
  the "genuinely SMT-driven" path the red-team review demanded.

Strong criterion: symbolic-witness ≥ 2× smart-random on PG REPEATABLE
READ. Headline interpretation should compare against smart-random,
not uniform-random — the latter inflates the ratio.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from jepsen_smt.campaign import (
    CampaignConfig, hit_rate, random_skeleton, run_campaign,
    smart_random_skeleton, symbolic_witness_skeleton, witness_skeleton,
)
from jepsen_smt.harness import run_postgres, run_sqlite


SUTS = [
    ("sqlite-serializable",      run_sqlite,   {}),
    ("postgres-repeatable-read", run_postgres, {"isolation": "REPEATABLE READ"}),
    ("postgres-serializable",    run_postgres, {"isolation": "SERIALIZABLE"}),
]

TARGETS = ["write-skew", "g2-item"]


def main(n: int, seed: int, outdir: Path) -> int:
    ts = time.strftime("%Y%m%d-%H%M%S")
    print(f"E1 (post-red-team): n={n} per method, seed={seed}")

    methods = [
        ("uniform-random",   lambda r: random_skeleton(r)),
        ("smart-random",     lambda r: smart_random_skeleton(r)),
        ("template-witness", lambda r: witness_skeleton(
            r, target=TARGETS[r.randrange(2)])),
        ("symbolic-witness", lambda r: symbolic_witness_skeleton(
            r, target=TARGETS[r.randrange(2)])),
    ]

    all_recs: dict[str, list] = {}
    for label, gen in methods:
        path = outdir / f"e1-{label}-{ts}.jsonl"
        print(f"\n→ {label}")
        cfg = CampaignConfig(experiment="E1", gen_method=label, n_skeletons=n,
                             suts=SUTS, output_path=path, seed=seed)
        all_recs[label] = run_campaign(cfg, generator=gen)

    print("\n=== Hit-rate summary (anomaly-classifying runs / total) ===")
    header = f"{'SUT':<30}"
    for label, _ in methods:
        header += f"  {label:>16}"
    print(header)
    for sut_label, _, _ in SUTS:
        row = f"{sut_label:<30}"
        for label, _ in methods:
            h, t = hit_rate(all_recs[label], sut_label)
            row += f"  {f'{h}/{t} ({100*h/t if t else 0:.0f}%)':>16}"
        print(row)

    # Honest ratios on PG REPEATABLE READ, vs each baseline.
    print("\n=== Ratios on PostgreSQL REPEATABLE READ ===")
    sut = "postgres-repeatable-read"
    base_uni = max(hit_rate(all_recs["uniform-random"], sut)[0] / n, 1 / (10 * n))
    base_smart = max(hit_rate(all_recs["smart-random"], sut)[0] / n, 1 / (10 * n))
    for label in ("template-witness", "symbolic-witness"):
        rate = hit_rate(all_recs[label], sut)[0] / n
        print(f"  {label:<20} vs uniform-random: {rate / base_uni:>5.1f}x"
              f"   vs smart-random: {rate / base_smart:>5.1f}x")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("-n", type=int, default=20, help="skeletons per method")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--outdir", type=Path, default=Path("runs/e1"))
    a = ap.parse_args()
    sys.exit(main(a.n, a.seed, a.outdir))
