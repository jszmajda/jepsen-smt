"""E13 corpus comparison: run symbolic-witness skeletons against
PostgreSQL REPEATABLE READ, capture observations (with realtime
info), then ask both Elle and E13 to classify each. Report
per-fixture agreement and quantitative summary.

This is the corpus expansion the user asked for: instead of 6
hand-typed fixtures, drive ~50 generated workloads through a real
DB and see how often E13 and Elle agree.
"""

from __future__ import annotations

import argparse
import json
import random
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

from jepsen_smt.campaign import symbolic_witness_skeleton
from jepsen_smt.elle_bridge import classify_batch as elle_classify_batch
from jepsen_smt.harness import run_postgres
from jepsen_smt.inference import classify as e13_classify


def normalize(model_name: str | None) -> str:
    if model_name is None:
        return "(none)"
    if model_name in ("strict-serializable", "serializable"):
        return "ser-band"
    if model_name == "snapshot-isolation":
        return "si"
    if model_name == "read-committed":
        return "rc"
    return model_name


def main(n: int, seed: int) -> int:
    rng = random.Random(seed)
    targets = ["write-skew", "g2-item"]
    print(f"E13 corpus: {n} symbolic-witness skeletons -> PG-RR -> Elle vs E13")

    # Reset PG state
    subprocess.run(
        ["/opt/homebrew/opt/postgresql@16/bin/psql",
         "-d", "jepsen_smt_redteam",
         "-c", "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
               "WHERE datname='jepsen_smt_redteam' AND pid <> pg_backend_pid()"],
        capture_output=True, check=False,
    )
    time.sleep(1)

    # 1. Generate skeletons + run against PG, deduplicating by encoding_hash
    # (per RED_TEAM_E13_CORPUS: symbolic_witness_skeleton produces dupes
    # under fixed seed; counting them as independent test points
    # inflates N).
    from jepsen_smt.campaign import _hash_skeleton
    observations = []
    seen_hashes: set[str] = set()
    attempts = 0
    while len(observations) < n and attempts < n * 3:
        attempts += 1
        out = symbolic_witness_skeleton(rng, target=targets[rng.randrange(2)])
        if out is None:
            continue
        sk, _, _ = out
        h = _hash_skeleton(sk)
        if h in seen_hashes:
            continue
        seen_hashes.add(h)
        obs = run_postgres(sk, isolation="REPEATABLE READ")
        observations.append(obs)
    print(f"  collected {len(observations)} distinct observations "
          f"from PG-RR ({attempts} attempts)")

    # 2. Classify via Elle (batch, one JVM startup)
    print("  classifying with Elle...")
    t0 = time.perf_counter()
    elle_verdicts = elle_classify_batch(observations, timeout_s=600.0)
    print(f"    Elle: {time.perf_counter() - t0:.1f}s")

    # 3. Classify via E13 (in-process)
    print("  classifying with E13...")
    t0 = time.perf_counter()
    e13_verdicts = [e13_classify(obs) for obs in observations]
    print(f"    E13: {time.perf_counter() - t0:.1f}s")

    # 4. Compare
    print(f"\n=== Cross-classifier agreement on {len(observations)} histories ===")
    matrix: Counter[tuple[str, str]] = Counter()
    full_agree = 0
    band_agree = 0
    for elle_v, e13_v in zip(elle_verdicts, e13_verdicts):
        elle_full = elle_v.strongest_consistency or "(none)"
        e13_full = e13_v.strongest_consistency or "(none)"
        if elle_full == e13_full:
            full_agree += 1
        if normalize(elle_full) == normalize(e13_full):
            band_agree += 1
        matrix[(elle_full, e13_full)] += 1

    print(f"\n  exact-match (e.g. ser == ser):   {full_agree}/{len(observations)} "
          f"({100*full_agree/len(observations) if observations else 0:.0f}%)")
    print(f"  band-match (strict-ser ~ ser):    {band_agree}/{len(observations)} "
          f"({100*band_agree/len(observations) if observations else 0:.0f}%)")

    print("\n=== Verdict matrix (Elle x E13) ===")
    print(f"  {'Elle':<22s} {'E13':<22s} count")
    for (elle, e13), c in sorted(matrix.items(), key=lambda x: -x[1]):
        marker = "" if elle == e13 else "  <-"
        print(f"  {elle:<22s} {e13:<22s} {c}{marker}")

    # Persist
    out_path = Path(f"runs/e13/corpus-{time.strftime('%Y%m%d-%H%M%S')}.jsonl")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w") as f:
        for obs, ev, e3v in zip(observations, elle_verdicts, e13_verdicts):
            f.write(json.dumps({
                "elle": ev.strongest_consistency,
                "elle_per_model": ev.per_model,
                "elle_anomalies": ev.anomaly_types,
                "e13": e3v.strongest_consistency,
                "e13_per_model": e3v.per_model,
                "e13_notes": e3v.notes,
                "n_txns": obs.skeleton.n_txns,
            }) + "\n")
    print(f"\nrecords: {out_path}")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("-n", type=int, default=30)
    ap.add_argument("--seed", type=int, default=42)
    a = ap.parse_args()
    sys.exit(main(a.n, a.seed))
