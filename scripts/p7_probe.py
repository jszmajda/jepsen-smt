"""P7 fast-fail probe: SUT concurrency observability.

Run 5 small histories against SQLite SERIALIZABLE and PostgreSQL
REPEATABLE READ. Check that the externally-observable read-sets are
measurable for each SUT and that at least one history shows divergent
behavior between SUTs. Per PLAN.md, this gates E11.

Kill criterion: SQLite's commit serialization is so tight that no
concurrency observably reaches both SUTs (i.e. SQLite always blocks
or serialises before PG sees anything different).
"""

from __future__ import annotations

import sys

from jepsen_smt.harness import Observation, run_postgres, run_sqlite
from jepsen_smt.model import Op, Skeleton, Transaction
from jepsen_smt.oracle import Verdict, classify


SKELETONS = [
    # 1. canonical write-skew — known to diverge under SI
    Skeleton(transactions=[
        Transaction(0, [Op.r(0), Op.r(1), Op.w(1, 100)]),
        Transaction(1, [Op.r(0), Op.r(1), Op.w(0, 200)]),
    ], n_keys=2),
    # 2. lost-update structure (both RMW same key)
    Skeleton(transactions=[
        Transaction(0, [Op.r(0), Op.w(0, 100)]),
        Transaction(1, [Op.r(0), Op.w(0, 200)]),
    ], n_keys=1),
    # 3. read-only — should be legal everywhere
    Skeleton(transactions=[
        Transaction(0, [Op.r(0), Op.r(1)]),
        Transaction(1, [Op.r(0), Op.r(1)]),
    ], n_keys=2),
    # 4. disjoint writes — no conflict expected
    Skeleton(transactions=[
        Transaction(0, [Op.r(0), Op.w(0, 100)]),
        Transaction(1, [Op.r(1), Op.w(1, 200)]),
    ], n_keys=2),
    # 5. G2-item structure
    Skeleton(transactions=[
        Transaction(0, [Op.r(0), Op.w(1, 100)]),
        Transaction(1, [Op.r(1), Op.w(0, 200)]),
    ], n_keys=2),
]


def summarise(obs: Observation) -> dict:
    """Compact summary of an Observation: per-tx commit/abort + read values."""
    return {
        "aborted": dict(obs.aborted),
        "reads": {f"{tid}.{op}": v for (tid, op), v in obs.reads.items()},
    }


def main() -> int:
    print("P7 probe: SUT observability across SQLite vs Postgres SI vs Postgres SSI\n")
    sut_runs = [
        ("sqlite-serializable",      lambda sk: run_sqlite(sk),                                {}),
        ("postgres-repeatable-read", lambda sk: run_postgres(sk, isolation="REPEATABLE READ"), {}),
        ("postgres-serializable",    lambda sk: run_postgres(sk, isolation="SERIALIZABLE"),    {}),
    ]
    diverged_pairs = 0
    pairs_compared = 0
    measurable_runs = 0
    total_runs = 0

    for i, sk in enumerate(SKELETONS):
        print(f"--- skeleton #{i} ---")
        obs_per_sut = []
        for label, runner, _ in sut_runs:
            obs = runner(sk)
            v = classify(obs).verdict
            committed = sum(1 for t, ab in obs.aborted.items() if not ab)
            print(f"  {label:30s}  verdict={v.value:18s}  "
                  f"committed={committed}/{sk.n_txns}  "
                  f"reads={dict(obs.reads)}")
            obs_per_sut.append((label, summarise(obs), v))
            total_runs += 1
            if obs.reads:
                measurable_runs += 1

        # Compare pairwise
        for a in range(len(obs_per_sut)):
            for b in range(a + 1, len(obs_per_sut)):
                la, sa, va = obs_per_sut[a]
                lb, sb, vb = obs_per_sut[b]
                pairs_compared += 1
                if va != vb:
                    diverged_pairs += 1
                    print(f"    DIVERGE: {la} -> {va.value} vs {lb} -> {vb.value}")
        print()

    print(f"=== Summary ===")
    print(f"  measurable runs (had observed reads): {measurable_runs}/{total_runs}")
    print(f"  diverged SUT-pairs: {diverged_pairs}/{pairs_compared}")
    print(f"\n=== Verdict ===")
    if measurable_runs < total_runs * 0.5:
        print(f"  KILLS E11: <50% of runs produced measurable read-sets.")
        return 1
    if diverged_pairs == 0:
        print(f"  KILLS E11: zero divergence — SUTs always agree.")
        return 1
    print(f"  PASSES: {measurable_runs}/{total_runs} runs measurable; "
          f"{diverged_pairs}/{pairs_compared} SUT-pairs diverged on at least one history.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
