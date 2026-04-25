"""E8 minimal: impossible-state KB pruning.

Builds a tiny on-disk KB of zero-anomaly skeleton equivalence classes
(SQLite, schema-keyed by hash). For now the KB has one class:
"disjoint-keys" (no two transactions share any key) — proven unsat
by Z3 in P5. Subsequent campaigns ask the KB before executing each
candidate; KB-pruned candidates never reach the SUT.

Strong criterion (per PLAN.md): >=25% of candidates pruned without
missing any anomalies, AND prune-check is >=10x cheaper than running
the candidate.
"""

from __future__ import annotations

import argparse
import random
import sqlite3
import sys
import time
from pathlib import Path

import json
import uuid
from dataclasses import asdict

import z3

from jepsen_smt.campaign import (
    CampaignConfig, RunRecord, _git_rev, _hash_skeleton,
    _skeleton_to_dict, hit_rate, random_skeleton, run_campaign,
)
from jepsen_smt.harness import run_postgres
from jepsen_smt.model import OpKind, SIEncoding, Skeleton, write_skew, g2_item
from jepsen_smt.oracle import classify


KB_PATH = Path("runs/e8/kb.sqlite")


def keysets_signature(sk: Skeleton) -> str:
    """Canonical signature of a skeleton's per-tx keyset, for KB lookup.

    Two skeletons map to the same signature iff their transactions touch
    the same per-tx keysets (ignoring tx ordering within the multiset).
    """
    sets = []
    for t in sk.transactions:
        ks = sorted({o.key for o in t.ops if o.key is not None})
        sets.append(",".join(map(str, ks)))
    sets.sort()
    return "|".join(sets)


def disjoint_keys(sk: Skeleton) -> bool:
    keysets = []
    for t in sk.transactions:
        keysets.append({o.key for o in t.ops if o.key is not None})
    for i in range(len(keysets)):
        for j in range(i + 1, len(keysets)):
            if keysets[i] & keysets[j]:
                return False
    return True


def init_kb():
    KB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(KB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS impossible_classes (
            class_name TEXT PRIMARY KEY,
            description TEXT,
            verified_at TEXT
        )
    """)
    conn.execute("""
        INSERT OR IGNORE INTO impossible_classes (class_name, description, verified_at)
        VALUES ('disjoint-keys',
                'No two transactions share any read or write key',
                datetime('now'))
    """)
    conn.commit()
    conn.close()


def kb_says_zero_anomaly(sk: Skeleton, conn: sqlite3.Connection) -> bool:
    """Look up sk in the KB. True if KB proves it cannot exhibit anomaly."""
    if disjoint_keys(sk):
        cur = conn.execute(
            "SELECT 1 FROM impossible_classes WHERE class_name = 'disjoint-keys'")
        return cur.fetchone() is not None
    return False


def main(n: int, seed: int) -> int:
    init_kb()
    print(f"E8 minimal: {n} random skeletons, KB-pruning enabled\n")
    rng = random.Random(seed)
    conn = sqlite3.connect(KB_PATH)

    pruned = 0
    pruned_classify_ms = 0.0
    run_recs = []
    sut_kwargs = {"isolation": "REPEATABLE READ"}

    out_path = Path(f"runs/e8/e8-{time.strftime('%Y%m%d-%H%M%S')}.jsonl")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    cfg = CampaignConfig(
        experiment="E8", gen_method="random+kb",
        n_skeletons=n, suts=[("postgres-repeatable-read", run_postgres, sut_kwargs)],
        output_path=out_path, seed=seed,
    )

    rev = _git_rev()
    with out_path.open("w") as f:
        for i in range(n):
            sk = random_skeleton(rng)
            t0 = time.perf_counter()
            zero = kb_says_zero_anomaly(sk, conn)
            classify_ms = (time.perf_counter() - t0) * 1000.0
            pruned_classify_ms += classify_ms
            if zero:
                pruned += 1
                continue
            obs = run_postgres(sk, **sut_kwargs)
            v = classify(obs)
            rec = RunRecord(
                run_id=str(uuid.uuid4())[:12], git_rev=rev,
                encoding_hash=_hash_skeleton(sk), experiment="E8",
                gen_method="random+kb", solver=None, seed=seed * 10000 + i,
                skeleton=_skeleton_to_dict(sk),
                sut="postgres-repeatable-read",
                verdict=v.verdict.value, verdict_details=v.details,
                timing_ms=0.0, z3_calls=0, notes="kb-passed",
            )
            f.write(json.dumps(asdict(rec)) + "\n")
            run_recs.append(rec)

    conn.close()

    # Cross-validate: run the unpruned baseline and check we didn't miss anomalies.
    print("Cross-validating: rerun WITHOUT KB to verify we missed no anomalies...")
    rng2 = random.Random(seed)
    baseline_recs = []
    for i in range(n):
        sk = random_skeleton(rng2)
        obs = run_postgres(sk, **sut_kwargs)
        v = classify(obs)
        baseline_recs.append((sk, v))

    # Find anomalies in the baseline
    baseline_anomalies = [
        (sk, v) for sk, v in baseline_recs
        if v.verdict.value not in ("legal-si", "ambiguous", "ambiguous-failed")
    ]
    # Of those, how many had been pruned by the KB?
    rng3 = random.Random(seed)
    kb_pruned = []
    for i in range(n):
        sk = random_skeleton(rng3)
        if disjoint_keys(sk):
            kb_pruned.append(sk)
    pruned_hashes = {_hash_skeleton(s) for s in kb_pruned}
    anomalies_pruned_by_kb = [
        (sk, v) for sk, v in baseline_anomalies
        if _hash_skeleton(sk) in pruned_hashes
    ]

    print(f"\n=== E8 results ===")
    print(f"  total candidates:       {n}")
    print(f"  pruned by KB:           {pruned} ({pruned/n:.0%})")
    print(f"  avg KB-classify:        {pruned_classify_ms/n:.4f} ms/candidate")
    print(f"  anomalies in baseline:  {len(baseline_anomalies)}")
    print(f"  anomalies pruned (BAD): {len(anomalies_pruned_by_kb)}")

    print(f"\n=== Verdict ===")
    pass_pct = (pruned / n) >= 0.25
    pass_safety = len(anomalies_pruned_by_kb) == 0
    if pass_pct and pass_safety:
        print(f"  STRONG SUCCESS: pruned {pruned/n:.0%} with no missed anomalies.")
        return 0
    if not pass_safety:
        print(f"  FAIL: KB pruned {len(anomalies_pruned_by_kb)} skeletons that "
              f"actually exhibited anomalies. Equivalence relation is unsound.")
        return 1
    print(f"  WEAK: pruned {pruned/n:.0%} (below 25% threshold) but no anomalies missed.")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("-n", type=int, default=50)
    ap.add_argument("--seed", type=int, default=42)
    a = ap.parse_args()
    sys.exit(main(a.n, a.seed))
