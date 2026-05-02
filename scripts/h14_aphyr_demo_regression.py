"""H14 Aphyr demo regression test.

Locks in the headline R3-validated transition for the closed-loop
demo against PG REPEATABLE READ:

  iter 0: report_level=strict-serializable, H=1.585, family_size=3, free=1
  iter 1: report_level=strict-serializable, H=0.000, family_size=1, free=0

Requires a live PostgreSQL instance at
`postgresql://localhost/jepsen_smt_redteam`. If PG is unreachable,
the test prints a SKIP marker and exits 0.

Run:
    PYTHONPATH=src python3 scripts/h14_aphyr_demo_regression.py
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

# Make the demo importable.
sys.path.insert(0, str(Path(__file__).parent))


def banner(s: str) -> None:
    print()
    print("=" * 72)
    print(s)
    print("=" * 72)


def _pg_reachable() -> bool:
    try:
        import psycopg
        with psycopg.connect(
            "postgresql://localhost/jepsen_smt_redteam",
            connect_timeout=2,
        ) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchone()
        return True
    except Exception as e:  # noqa: BLE001
        print(f"  PG unreachable: {e!r}")
        return False


def test_h14_aphyr_demo_converges_in_one_iteration() -> None:
    """The closed loop should converge in 1 iteration with the
    R3-validated headline numbers."""
    banner("H14 Aphyr demo: end-to-end convergence in 1 iteration")

    if not _pg_reachable():
        print("SKIP: PostgreSQL not reachable at "
              "postgresql://localhost/jepsen_smt_redteam")
        return

    import h14_aphyr_demo  # type: ignore

    trace = h14_aphyr_demo.run_h14_loop()
    fh = trace["family_history"]
    assert len(fh) >= 2, f"expected >=2 family snapshots, got {len(fh)}"
    initial = fh[0]
    final = fh[-1]

    # Iter 0 (initial): R3 F-B headline.
    assert initial["iter"] == 0
    assert initial["report_level"] == "strict-serializable", (
        f"initial report_level: expected strict-serializable, "
        f"got {initial['report_level']!r}"
    )
    assert initial["family_size"] == 3, (
        f"initial family_size: expected 3, got {initial['family_size']}"
    )
    assert initial["n_free"] == 1, (
        f"initial n_free: expected 1, got {initial['n_free']}"
    )
    assert initial["n_forced"] == 1, (
        f"initial n_forced: expected 1, got {initial['n_forced']}"
    )
    assert initial["n_unresolved"] == 0, (
        f"initial n_unresolved: expected 0, got {initial['n_unresolved']}"
    )
    assert abs(initial["h_before"] - math.log2(3)) < 1e-6, (
        f"initial H: expected log2(3) = 1.585, got {initial['h_before']:.3f}"
    )
    assert initial["consistent_with"].get("strict-serializable") is True
    assert initial["consistent_with"].get("snapshot-isolation") is True
    print(f"PASS: initial snapshot matches R3 F-B "
          f"(level={initial['report_level']}, fam_sz=3, "
          f"free=1, H={initial['h_before']:.3f}).")

    # Final iter 1 (after one probe + retroactive-prepend merge):
    # R3 F-D headline.
    assert trace["convergence_reason"] == "resolved", (
        f"convergence_reason: expected 'resolved', "
        f"got {trace['convergence_reason']!r}"
    )
    assert trace["iterations"] == 1, (
        f"iterations: expected 1, got {trace['iterations']}"
    )
    assert final["report_level"] == "strict-serializable"
    assert final["family_size"] == 1, (
        f"final family_size: expected 1, got {final['family_size']}"
    )
    assert final["n_free"] == 0
    assert final["n_forced"] == 2, (
        f"final n_forced: expected 2 (T0,k=0 and T0,k=2), "
        f"got {final['n_forced']}"
    )
    assert final["n_unresolved"] == 0
    assert abs(final["h_before"]) < 1e-9, (
        f"final H: expected 0.0, got {final['h_before']:.3f}"
    )
    print(f"PASS: final snapshot matches R3 F-D "
          f"(level={final['report_level']}, fam_sz=1, "
          f"free=0, H={final['h_before']:.3f}).")

    # Transition: H 1.585 -> 0.000, free 1 -> 0, family_size 3 -> 1.
    delta_h = initial["h_before"] - final["h_before"]
    assert abs(delta_h - math.log2(3)) < 1e-6, (
        f"delta H: expected log2(3) = 1.585, got {delta_h:.3f}"
    )
    print(f"PASS: H narrowed by {delta_h:.3f} bits in 1 iteration "
          f"({initial['h_before']:.3f} -> {final['h_before']:.3f}).")
    print(f"PASS: free positions: {initial['n_free']} -> "
          f"{final['n_free']}; family_size: {initial['family_size']} -> "
          f"{final['family_size']}.")


def main() -> None:
    banner("H14 Aphyr demo regression tests")
    test_h14_aphyr_demo_converges_in_one_iteration()
    banner("All regression tests PASSED")


if __name__ == "__main__":
    main()
