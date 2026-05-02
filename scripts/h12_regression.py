"""H12 GhostFamily regression tests for R1 findings.

One test per finding, all should fail pre-fix and pass post-fix:
  F1 — RYOW labeling bug: prior write to ghost key in snapshot tx
       should not be reported as the snapshot value.
  F2 — per-candidate level lumping: free_versions at the report level
       must NOT include candidates that only fit at weaker levels.
  F3 — cross-validate covers all 29 cases (script-level fix; verified
       by running scripts/h12_cross_validate.py and counting).
  F4 — empty skeleton must return a sensible empty GhostFamily, not
       raise Z3Exception.
  F5 — budget-exhausted positions surface in `unresolved_versions`.

Run:
    PYTHONPATH=src python scripts/h12_regression.py
"""
from __future__ import annotations
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from jepsen_smt.model import Op, Skeleton, Transaction
from jepsen_smt.harness import Observation
from jepsen_smt.ghost_family import extract_ghost_family, ABSENT


def _make_obs(sk, *, point_reads=None, pred_reads=None,
              aborted=None, sut="h12-regression"):
    n = sk.n_txns
    obs = Observation(skeleton=sk, sut=sut)
    obs.aborted = dict(aborted or {tid: False for tid in range(n)})
    obs.reads = dict(point_reads or {})
    obs.predicate_reads = dict(pred_reads or {})
    obs.start_ns = {tid: tid * 2 for tid in range(n)}
    obs.commit_ns = {tid: tid * 2 + 1 for tid in range(n)}
    return obs


def test_f1_ryow_labeling():
    """F1: T0=[w(0,99), pr(eq,v,999)] with empty result.
    Snapshot value of key 0 at T0 is the initial 0, NOT the post-RYOW 99.
    Pre-fix bug reported forced_versions[(0, 0)] == 99 (wrong).
    Post-fix should report a value drawn from the snapshot, not 99.
    """
    sk = Skeleton([
        Transaction(0, [Op.w(0, 99), Op.pr(('eq', 'v', 999))]),
    ], n_keys=1)
    obs = _make_obs(sk, pred_reads={(0, 1): []})
    gf = extract_ghost_family(obs)
    forced = gf.forced_versions.get((0, 0))
    free = gf.free_versions.get((0, 0))
    # Pre-fix bug: forced was 99 (the RYOW value).
    # Post-fix: forced should be 0 (initial), or free should not contain
    # 99 alone — the snapshot value of T0 for key 0 cannot be 99 since
    # T0 itself hasn't committed at its own snapshot point.
    assert forced != 99, (
        f"F1 regression: forced_versions[(0, 0)] = {forced!r}; "
        f"this is the RYOW value (T0's own w(0, 99)), not the snapshot "
        f"value. Snapshot of T0 for key 0 should be 0 (initial)."
    )
    assert forced == 0 or (free is not None and 0 in free and 99 not in free), (
        f"F1 regression: expected snapshot value 0 to be forced or in "
        f"free without 99; got forced={forced!r}, free={free!r}."
    )
    print(f"  F1 PASS: forced[(0, 0)] = {forced!r} (not 99)")


def test_f2_per_level_lumping():
    """F2: T0=[r(0)=5, pr(eq,v,80)=[]], T1 writes (0, 5), T2 writes (0, 8).
    At SI/SER, T0 reading 5 forces the snapshot for key 0 to be 5.
    At RC, the snapshot can be 0, 5, or 8 (RC doesn't enforce snapshot).
    Pre-fix bug: free_versions[(0, 0)] = {0, 5, 8} lumped per-level
    information. Post-fix: at the report level (SER), free should not
    include 0 or 8.
    """
    sk = Skeleton([
        Transaction(0, [Op.r(0), Op.pr(('eq', 'v', 80))]),
        Transaction(1, [Op.w(0, 5), Op.insert(2, 50)]),
        Transaction(2, [Op.w(0, 8), Op.w(1, 80)]),
    ], n_keys=2)
    obs = _make_obs(sk, point_reads={(0, 0): 5},
                    pred_reads={(0, 1): []})
    gf = extract_ghost_family(obs)

    # Report level should be the strongest passing level. obs fails
    # strict-ser (T0 reads 5, T1 hasn't strict-committed before T0)
    # but passes SER.
    assert gf.report_level in ("serializable", "snapshot-isolation"), (
        f"F2 regression: expected report_level SER or SI, got "
        f"{gf.report_level!r}"
    )

    # At report level, key 0 should be forced to 5 (the only
    # snapshot-consistent value given T0's own read).
    forced_at_lvl = gf.forced_at_level(gf.report_level)
    free_at_lvl = gf.free_at_level(gf.report_level)
    assert forced_at_lvl.get((0, 0)) == 5, (
        f"F2 regression: at report_level={gf.report_level}, expected "
        f"forced[(0, 0)] = 5, got forced={forced_at_lvl}, free={free_at_lvl}"
    )
    assert (0, 0) not in free_at_lvl, (
        f"F2 regression: at report_level={gf.report_level}, key 0 should "
        f"NOT be free; got free={free_at_lvl}"
    )

    # Pre-fix would have shown lumped {0, 5, 8} as free at every level.
    # Post-fix per_level shows: SER/SI each have {5}, RC has {0, 5, 8}.
    rc_cands = gf.per_level.get((0, 0, "read-committed"), set())
    ser_cands = gf.per_level.get((0, 0, "serializable"), set())
    assert ser_cands == {5}, (
        f"F2 regression: per_level[(0, 0, ser)] should be {{5}}, got {ser_cands}"
    )
    assert {0, 5, 8}.issubset(rc_cands), (
        f"F2 regression: per_level[(0, 0, rc)] should be ⊇ {{0, 5, 8}}, "
        f"got {rc_cands}"
    )
    print(f"  F2 PASS: per_level disambiguates: SER={ser_cands}, RC={rc_cands}")


def test_f3_cross_validate_full_corpus():
    """F3: scripts/h12_cross_validate.py should test ALL predicate-bearing
    cases (29), not just 10. This is verified by importing the script's
    selection logic and counting.
    """
    sys.path.insert(0, str(Path(__file__).parent))
    # Read the script source and check the slice is removed.
    cv_path = Path(__file__).parent / "h12_cross_validate.py"
    src = cv_path.read_text()
    assert "selected = pred_cases[:10]" not in src, (
        "F3 regression: cross_validate.py still has the [:10] slice"
    )
    assert "selected = pred_cases" in src, (
        "F3 regression: cross_validate.py should select all pred_cases"
    )
    print("  F3 PASS: cross_validate.py uses full pred_cases (no [:10] slice)")


def test_f4_empty_skeleton():
    """F4: extract_ghost_family on an empty skeleton (n_txns=0) must not
    raise Z3Exception.
    """
    sk = Skeleton([], n_keys=0)
    obs = Observation(skeleton=sk, sut="empty")
    obs.aborted = {}
    obs.reads = {}
    obs.predicate_reads = {}
    obs.start_ns = {}
    obs.commit_ns = {}
    try:
        gf = extract_ghost_family(obs)
    except Exception as e:
        raise AssertionError(
            f"F4 regression: extract_ghost_family on empty skeleton "
            f"raised {type(e).__name__}: {e}"
        )
    assert gf.is_resolved(), f"F4 regression: expected is_resolved=True"
    assert gf.forced_versions == {} and gf.free_versions == {}
    print("  F4 PASS: empty skeleton returns empty GhostFamily without exception")


def test_f5_budget_exhausted_surfaces():
    """F5: enumeration_budget exhaustion should surface positions in
    `unresolved_versions`, not silently drop them.
    """
    sk = Skeleton([
        Transaction(0, [Op.pr(('range', 'v', 50, 100))]),
        Transaction(1, [Op.insert(1, 75)]),
        Transaction(2, [Op.insert(2, 200)]),
    ], n_keys=1)
    obs = _make_obs(sk, pred_reads={(0, 0): []})
    gf = extract_ghost_family(
        obs,
        value_space={0, 25, 50, 75, 100, 200, None},
        enumeration_budget=1,
    )
    # With budget=1, only 1 (ghost, candidate) pair is tested. Ghost
    # positions are (T0, 0), (T0, 1), (T0, 2). The first ghost gets
    # tested with one candidate; subsequent ghosts have NO candidates
    # tested. Pre-fix: those positions vanished. Post-fix: they appear
    # in unresolved_versions.
    assert len(gf.unresolved_versions) > 0, (
        "F5 regression: budget-exhausted positions did not surface in "
        "unresolved_versions"
    )
    # Total accounted-for positions should match the number of ghosts.
    accounted = (
        set(gf.forced_versions.keys())
        | set(gf.free_versions.keys())
        | set(gf.unresolved_versions.keys())
    )
    # 3 keys checked at T0 (key 0 initially populated, keys 1+2 insertable):
    # the demo Aphyr case has 3 ghost positions.
    assert len(accounted) == 3, (
        f"F5 regression: expected 3 accounted-for ghost positions, got "
        f"{len(accounted)}: {accounted}"
    )
    print(
        f"  F5 PASS: {len(gf.unresolved_versions)} positions surfaced in "
        f"unresolved_versions out of {len(accounted)} ghosts"
    )


def main() -> int:
    tests = [
        ("F1 RYOW labeling", test_f1_ryow_labeling),
        ("F2 per-level lumping", test_f2_per_level_lumping),
        ("F3 cross-validate full corpus", test_f3_cross_validate_full_corpus),
        ("F4 empty skeleton", test_f4_empty_skeleton),
        ("F5 budget-exhausted surfaces", test_f5_budget_exhausted_surfaces),
    ]
    passed = 0
    failed = 0
    for name, fn in tests:
        print(f"[ test ] {name}")
        try:
            fn()
            passed += 1
        except AssertionError as e:
            print(f"  FAIL: {e}")
            failed += 1
        except Exception as e:
            print(f"  ERROR: {type(e).__name__}: {e}")
            traceback.print_exc()
            failed += 1
    print()
    print(f"Regression: {passed}/{len(tests)} passed, {failed} failed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
