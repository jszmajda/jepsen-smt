"""E11 minimal: differential isolation testing across SUTs.

Generate symbolic-witness skeletons, run each against three SUTs:
SQLite SERIALIZABLE, PostgreSQL REPEATABLE READ (= SI), PostgreSQL
SERIALIZABLE (SSI). Tabulate verdicts. Per the documented isolation
specs:

- All three SUTs should agree (no anomaly) on G1a, lost-update,
  read-skew (forbidden by SI and stricter levels).
- PG REPEATABLE READ should exhibit write-skew and G2-item; the other
  two should not (SI permits these; SER forbids).
- Any divergence outside this expected pattern is a bug or a vendor
  spec disagreement.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

from jepsen_smt.campaign import (
    CampaignConfig, run_campaign, symbolic_witness_skeleton,
)
from jepsen_smt.harness import run_postgres, run_sqlite


SUTS = [
    ("sqlite-serializable",      run_sqlite,   {}),
    ("postgres-repeatable-read", run_postgres, {"isolation": "REPEATABLE READ"}),
    ("postgres-serializable",    run_postgres, {"isolation": "SERIALIZABLE"}),
]

# Expected: which SUT exhibits which anomaly per documented spec.
EXPECTED_PERMITS = {
    "write-skew": {"postgres-repeatable-read"},
    "g2-item": {"postgres-repeatable-read"},
}


def main(n: int, seed: int) -> int:
    ts = time.strftime("%Y%m%d-%H%M%S")
    out = Path(f"runs/e11/e11-{ts}.jsonl")
    out.parent.mkdir(parents=True, exist_ok=True)

    print(f"E11 minimal: {n} symbolic-witness skeletons across 3 SUTs\n")

    targets = ["write-skew", "g2-item"]
    cfg = CampaignConfig(
        experiment="E11", gen_method="symbolic-witness",
        n_skeletons=n, suts=SUTS, output_path=out, seed=seed,
    )
    recs = run_campaign(cfg, generator=lambda r: symbolic_witness_skeleton(
        r, target=targets[r.randrange(2)]))

    # Group records by skeleton (encoding_hash) and SUT
    by_skel: dict[str, dict[str, str]] = defaultdict(dict)
    for r in recs:
        by_skel[r.encoding_hash][r.sut] = r.verdict

    # Per-anomaly verdict matrix (which SUT exhibited the anomaly)
    anomaly_by_sut: dict[str, Counter] = defaultdict(Counter)
    for skel_hash, sut_verdicts in by_skel.items():
        for sut, v in sut_verdicts.items():
            anomaly_by_sut[sut][v] += 1

    print("=== Per-SUT verdict counts ===")
    sut_labels = [s[0] for s in SUTS]
    all_verdicts = sorted({v for c in anomaly_by_sut.values() for v in c})
    header = f"{'verdict':25s}" + "".join(f"  {s:>26s}" for s in sut_labels)
    print(header)
    for v in all_verdicts:
        row = f"{v:25s}"
        for s in sut_labels:
            row += f"  {anomaly_by_sut[s][v]:>26d}"
        print(row)

    # Pairwise divergence and expected-pattern check.
    # NB: post-RED_TEAM_E11, "legal-but-degenerate" is treated as
    # NOT-EQUIVALENT-TO "legal-si" — a SUT that writer-locks tx1 and
    # never lets it run any reads is not "preventing the anomaly," it's
    # refusing to exercise the workload at all.
    print("\n=== Cross-SUT agreement ===")
    diverged = 0
    expected_diverge = 0
    unexpected = []
    sqlite_degenerate = 0
    for skel_hash, sut_verdicts in by_skel.items():
        verdicts = set(sut_verdicts.values())
        if sut_verdicts.get("sqlite-serializable") == "legal-but-degenerate":
            sqlite_degenerate += 1
        if len(verdicts) == 1:
            continue
        diverged += 1
        pg_rr = sut_verdicts.get("postgres-repeatable-read")
        # Expected SI-vs-SER pattern:
        # - PG RR exhibits the anomaly
        # - PG SER classifies legal-si (after aborting one tx)
        # - SQLite either classifies legal-si OR legal-but-degenerate
        is_expected = (
            pg_rr in ("write-skew", "g2-item")
            and sut_verdicts.get("postgres-serializable") == "legal-si"
            and sut_verdicts.get("sqlite-serializable")
                in ("legal-si", "legal-but-degenerate")
        )
        if is_expected:
            expected_diverge += 1
        else:
            unexpected.append((skel_hash[:8], sut_verdicts))

    total = len(by_skel)
    print(f"  total skeletons:                  {total}")
    print(f"  divergent SUT-triples:            {diverged}/{total} ({100*diverged/total:.0f}%)")
    print(f"  SQLite degenerate (writer-lock):  {sqlite_degenerate}/{total}")
    print(f"  matching expected SI/SER pattern: {expected_diverge}")
    print(f"  unexpected divergence:            {len(unexpected)}")
    if unexpected:
        print("\n  Unexpected divergences (first 5):")
        for h, sv in unexpected[:5]:
            print(f"    {h}: {sv}")

    print(f"\n=== Verdict ===")
    if diverged == 0:
        print(f"  WEAK: SUTs always agreed; nothing to test differentially.")
        return 0
    if unexpected:
        print(f"  STRONG: {len(unexpected)} unexpected divergences — potential vendor "
              f"spec disagreements or implementation bugs worth investigating.")
        return 0
    print(f"  STRONG: {expected_diverge}/{diverged} divergences match the expected "
          f"SI-vs-SER pattern. The framework cleanly distinguishes the three SUTs' "
          f"isolation strengths in practice.")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("-n", type=int, default=30)
    ap.add_argument("--seed", type=int, default=42)
    a = ap.parse_args()
    sys.exit(main(a.n, a.seed))
