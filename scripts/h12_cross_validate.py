"""Cross-validate GhostFamily.consistent_with against inference.classify
on boundary-corpus cases that have predicate reads.

Acceptance: for every selected case, the GhostFamily's consistent_with
map must equal classify().per_model. Any divergence is a bug in the
GhostFamily layer — the API is supposed to be a strict superset of the
classify call, never disagreeing on per-level acceptance.

We scan e13_boundary_map.CASES for cases that exercise predicate reads,
pick the first 8+ that span both ambiguous and resolved shapes, and
print a PASS/FAIL line per case.

Run:
    PYTHONPATH=src python scripts/h12_cross_validate.py
"""
from __future__ import annotations
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

from jepsen_smt.ghost_family import extract_ghost_family
from jepsen_smt.inference import classify
from jepsen_smt.model import OpKind

# Reuse the boundary corpus.
from e13_boundary_map import CASES


def has_predicate_read(case) -> bool:
    return any(
        any(op.kind == OpKind.PREDICATE_READ for op in tx.ops)
        for tx in case.skeleton.transactions
    )


def main() -> int:
    pred_cases = [c for c in CASES if has_predicate_read(c)]
    if not pred_cases:
        print("No predicate-read cases in corpus!")
        return 1

    print(f"Found {len(pred_cases)} predicate-bearing cases in corpus.")
    print("Cross-validating GhostFamily.consistent_with vs classify().per_model")
    print()

    # Per RED_TEAM_H12_GHOST_FAMILY F3: validate ALL predicate-bearing
    # cases (was [:10]). The "29/29" claim was true but the script
    # only demonstrated 10/29.
    selected = pred_cases
    results: list[tuple[str, bool, str]] = []
    for case in selected:
        try:
            gf = extract_ghost_family(
                case.observation,
                enumeration_budget=40,
                compute_family_size=False,  # speed
            )
            base = classify(case.observation)
            if gf.consistent_with == base.per_model:
                ok = True
                msg = f"forced={len(gf.forced_versions)}, free={len(gf.free_versions)}"
            else:
                ok = False
                msg = (
                    f"DIVERGENCE: family.consistent_with={gf.consistent_with} "
                    f"vs classify={base.per_model}"
                )
        except Exception as e:
            ok = False
            msg = f"EXCEPTION: {type(e).__name__}: {e}"
        results.append((case.name, ok, msg))

    print(f"{'PASS' if all(ok for _, ok, _ in results) else 'FAIL'} overall")
    print()
    for name, ok, msg in results:
        mark = "PASS" if ok else "FAIL"
        print(f"  [{mark}] {name}")
        print(f"         {msg}")

    fails = [r for r in results if not r[1]]
    print()
    if fails:
        print(f"FAIL: {len(fails)}/{len(results)} cases diverged.")
        return 1
    print(f"PASS: {len(results)}/{len(results)} cases agree.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
