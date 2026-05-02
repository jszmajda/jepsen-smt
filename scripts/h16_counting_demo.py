"""H16 demo: model counting (#SMT) over E13's existing SMT formulas.

Picks a small set of boundary cases from `e13_boundary_map.py` that
should highlight the difference between L-legality (binary) and
L-counts (cardinal). Runs the counter at all four isolation levels
and reports `(k_legal, n_total)` per level.

Also runs the ApproxMC bridge on a couple of cases as a sanity check.

Run with:
    .venv/bin/python -m scripts.h16_counting_demo

"""
from __future__ import annotations

import sys
from pathlib import Path

# Ensure project src is importable when running as a script.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from jepsen_smt.counting import (
    approxmc_count_dimacs, count_all_levels, CountResult,
)
from jepsen_smt.inference import classify

# Pull cases by name from boundary map.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from e13_boundary_map import CASES  # noqa: E402


# ---------- Pick a representative subset ----------

# Choices, with rationale:
#  - "RYOW predicate": single committed tx; n_total=1; counts must be 1
#    for every consistent level. Sanity floor.
#  - "read-only predicates": 2 committed txs, no ordering constraint
#    (no writes); n_total=2; ALL orders should be consistent at
#    strict-ser. Sanity that strict-ser can be > 1.
#  - "membership-phantom (eq)": 2 committed txs, RC-only history.
#    Expect (RC: 1/2, SI: 0/2, SER: 0/2). Discriminates levels.
#  - "insert-then-point-read-cross-tx": 2 txs, strict-ser, one read
#    forces order T0 < T1. Expect strict-ser count = 1, SER count = 1
#    (only one order satisfies). Tight constraint.
#  - "S2-shape DELETE pred=all sequential": 3 txs, real-time forces
#    one order at strict-ser, but SER allows reorders. Expect
#    strict-ser < SER count.
#  - "INSERT-DELETE-INSERT-NULL (real-time forces last)": 4 txs;
#    strict-SER infeasible, SER feasible via reorder. Expect
#    strict-ser=0/24 but SER>0.

PICK_NAMES = [
    "RYOW predicate",
    "read-only predicates",
    "membership-phantom (eq)",
    "insert-then-point-read-cross-tx",
    "S2-shape DELETE pred=all sequential",
    "INSERT-DELETE-INSERT-NULL (real-time forces last)",
]


def fmt_result(r: CountResult) -> str:
    cap = " (cap!)" if r.cap_reached else ""
    return f"{r.count}/{r.n_total}{cap}"


def main():
    by_name = {c.name: c for c in CASES}
    rows = []
    print("\n=== H16: Model counting per isolation level ===\n")
    print(f"{'case':<55} {'expected':<22} {'E13 verdict':<22}")
    print(f"{'  level':<55} {'count/N!':<14} {'consistent?':<14} {'elapsed_s':<10}")
    print("-" * 100)
    for name in PICK_NAMES:
        if name not in by_name:
            print(f"!! missing case: {name}")
            continue
        c = by_name[name]
        v = classify(c.observation)
        verdict = v.strongest_consistency or "(none)"
        print(f"{c.name:<55} {c.expected:<22} {verdict:<22}")
        results = count_all_levels(c.observation,
                                   max_models=2000,
                                   time_budget_s=20.0)
        for lvl in ("rc", "si", "ser", "strict-ser"):
            r = results[lvl]
            print(f"  {lvl:<53} {fmt_result(r):<14} "
                  f"{str(r.consistent):<14} {r.elapsed_s:>6.3f}s")
        rows.append((c.name, c.expected, verdict, results))
        print()

    # ApproxMC sanity check on two cases — one with known multiple SER
    # orders, one with a single forced order.
    print("=== ApproxMC bridge (sanity, raw CNF count, NOT projected) ===\n")
    for name in ("read-only predicates", "insert-then-point-read-cross-tx"):
        if name not in by_name:
            continue
        c = by_name[name]
        print(f"case: {c.name}")
        for lvl in ("ser", "si"):
            try:
                r = approxmc_count_dimacs(c.observation, level=lvl,
                                          epsilon=0.8, delta=0.2)
                print(f"  {lvl}: count≈{r.count}  ({r.notes[-1] if r.notes else ''})  "
                      f"{r.elapsed_s:.3f}s")
            except Exception as e:
                print(f"  {lvl}: ApproxMC bridge failed: {type(e).__name__}: {e}")
        print()

    return rows


if __name__ == "__main__":
    main()
