"""H12 demonstration: GhostFamily as a first-class output.

Shows the GhostFamily extraction on:
  (a) H11's ambiguous family demo case (key 1 unborn vs dead).
  (b) An Aphyr-style ambiguous-predicate example using `range`:
      a predicate read `('range', 'v', 50, 100)` returning `[]` over
      a 3-key universe with bounded values. The empty result is
      consistent with each key being absent or holding a value
      outside [50, 100].

Run:
    PYTHONPATH=src python scripts/h12_ghost_family_demo.py
"""
from __future__ import annotations
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from jepsen_smt.model import Op, Skeleton, Transaction
from jepsen_smt.harness import Observation
from jepsen_smt.ghost_family import extract_ghost_family
from jepsen_smt.inference import classify


def make_obs(sk: Skeleton, *, point_reads=None, pred_reads=None,
             aborted=None, sut="h12-demo") -> Observation:
    n = sk.n_txns
    obs = Observation(skeleton=sk, sut=sut)
    obs.aborted = dict(aborted or {tid: False for tid in range(n)})
    obs.reads = dict(point_reads or {})
    obs.predicate_reads = dict(pred_reads or {})
    obs.start_ns = {tid: tid * 2 for tid in range(n)}
    obs.commit_ns = {tid: tid * 2 + 1 for tid in range(n)}
    return obs


def banner(s: str) -> None:
    print()
    print("=" * 72)
    print(s)
    print("=" * 72)


def case_h11_ambiguous():
    banner("Case A: H11 ambiguous (3-tx history)")
    sk = Skeleton([
        Transaction(0, [Op.pr(('lt', 'v', 100)), Op.w(0, 1)]),
        Transaction(1, [Op.insert(1, 50)]),
        Transaction(2, [Op.delete(1), Op.r(0)]),
    ], n_keys=1)
    obs = make_obs(
        sk,
        pred_reads={(0, 0): [(0, 0)]},
        point_reads={(2, 1): 0},
        sut="h12-h11-ambiguous",
    )
    family = extract_ghost_family(obs)
    print(family.summarize())
    print()
    base = classify(obs)
    print(f"baseline classify().per_model = {base.per_model}")
    print(f"family.consistent_with        = {family.consistent_with}")
    assert base.per_model == family.consistent_with, (
        "GhostFamily.consistent_with must mirror classify().per_model"
    )


def case_aphyr_range():
    banner("Case B: Aphyr-style range-empty over 3 keys")
    # T0 reads `range,v,50,100` returning [] over 3 keys (0, 1, 2).
    # T1 inserts (1, 75) — within the predicate range.
    # T2 inserts (2, 200) — outside the predicate range.
    # The empty observation must be consistent with each key being
    # absent (unborn) or holding a value outside [50, 100]. Under the
    # post-F2-fix per-level decomposition: at strict-SER report level,
    # T2 must commit AFTER T0's snapshot (real-time), so key 2 is
    # forced ABSENT (200 only consistent at weaker levels — see
    # family.per_level for the explicit per-level breakdown).
    sk = Skeleton([
        Transaction(0, [Op.pr(('range', 'v', 50, 100))]),
        Transaction(1, [Op.insert(1, 75)]),
        Transaction(2, [Op.insert(2, 200)]),
    ], n_keys=1)  # only key 0 is initially populated
    obs = make_obs(
        sk,
        pred_reads={(0, 0): []},
        sut="h12-aphyr-range",
    )
    family = extract_ghost_family(
        obs,
        value_space={0, 25, 50, 75, 100, 200, None},
    )
    print(family.summarize())
    print()
    print("per-level for (T0, k=2):")
    for lvl in ("strict-serializable", "serializable",
                "snapshot-isolation", "read-committed"):
        cands = family.per_level.get((0, 2, lvl), set())
        pretty = sorted(
            ("ABSENT" if v is None else repr(v)) for v in cands
        )
        print(f"    {lvl}: {{{', '.join(pretty)}}}")
    print()
    base = classify(obs)
    print(f"baseline classify().per_model = {base.per_model}")
    print(f"family.consistent_with        = {family.consistent_with}")
    assert base.per_model == family.consistent_with


def case_resolved_phantom():
    banner("Case C: predicate-read whose ghost is forced (sanity)")
    # T0 inserts (0, 5); T1 reads pr(eq,v,5) returning [(0, 5)] —
    # no missing matchable rows, so no ghost positions.
    sk = Skeleton([
        Transaction(0, [Op.insert(0, 5)]),
        Transaction(1, [Op.pr(('eq', 'v', 5))]),
    ], n_keys=0)
    obs = make_obs(
        sk,
        pred_reads={(1, 0): [(0, 5)]},
        sut="h12-resolved",
    )
    family = extract_ghost_family(obs)
    print(family.summarize())
    print(f"is_resolved? {family.is_resolved()} (n_free={family.n_free()})")


def main() -> None:
    banner("H12 GhostFamily demo")
    print("Demonstrates the GhostFamily API: forced versions, free")
    print("versions, per-level family acceptance, family size, on three")
    print("predicate-bearing observations.")

    case_h11_ambiguous()
    case_aphyr_range()
    case_resolved_phantom()

    banner("Summary")
    print("""
The GhostFamily output exposes the family-of-DSGs implicit in E13's
encoding as a first-class structured value. Forced positions are values
the family pins; free positions are dimensions where multiple
invisible-version assignments are individually consistent. The
consistent_with map mirrors the per-isolation-level verdict from
inference.classify, providing the family-acceptance information.

Bounded enumeration is intentional — true symbolic free-set
characterization via Z3 is harder and out of scope for this experiment;
within the bounded value-space, the API gives a structured answer that
strictly extends what inference.classify alone produces.
""")


if __name__ == "__main__":
    main()
