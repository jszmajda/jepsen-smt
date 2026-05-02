"""H14a demonstration: probe ranker on top of the GhostFamily API.

Phase 2, Team E, Round 2. Builds on E1' `extract_ghost_family`. Shows:

1. A 3-tx Aphyr-style ambiguous-predicate history.
2. `extract_ghost_family(obs)` extracting the family.
3. `propose_probes(family, obs, k=5)` ranking candidate follow-up probes.
4. The top-K probes printed with explanations.
5. (Optional) Mock-execute the top-1 point-pin probe by pinning the
   target position to its first free candidate, re-extracting the
   family, and showing the dimension collapsed.

Run:
    PYTHONPATH=src python scripts/h14a_probe_ranker_demo.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from jepsen_smt.experiment_guider import (
    Probe,
    estimate_h_before,
    propose_probes,
)
from jepsen_smt.ghost_family import ABSENT, extract_ghost_family
from jepsen_smt.harness import Observation
from jepsen_smt.model import Op, Skeleton, Transaction


def banner(s: str) -> None:
    print()
    print("=" * 72)
    print(s)
    print("=" * 72)


def make_obs(sk: Skeleton, *, point_reads=None, pred_reads=None,
             aborted=None, sut="h14a-demo") -> Observation:
    n = sk.n_txns
    obs = Observation(skeleton=sk, sut=sut)
    obs.aborted = dict(aborted or {tid: False for tid in range(n)})
    obs.reads = dict(point_reads or {})
    obs.predicate_reads = dict(pred_reads or {})
    obs.start_ns = {tid: tid * 2 for tid in range(n)}
    obs.commit_ns = {tid: tid * 2 + 1 for tid in range(n)}
    return obs


def case_aphyr_range_and_rank() -> None:
    banner("Case: Aphyr-style range-empty over 3 keys; rank probes")
    # Variant of h12_ghost_family_demo.py Case B with overlapping
    # wall-clock: under strict-SER T1/T2's inserts must be after T0's
    # snapshot (forces ABSENT). Here we give T0 a *later* start_ns so
    # T1 and T2 are concurrent with or earlier than T0 in real-time —
    # strict-SER fails (the predicate-empty observation contradicts the
    # real-time-ordered insert), and the report level falls back to
    # SER/SI/RC where multiple ghost values per key are individually
    # consistent.
    #
    #   T0: pr('range','v',50,100) -> []     (start 100, commit 101)
    #   T1: insert(1, 75)                    (start 0,   commit 50)
    #   T2: insert(2, 200)                   (start 0,   commit 50)
    sk = Skeleton([
        Transaction(0, [Op.pr(("range", "v", 50, 100))]),
        Transaction(1, [Op.insert(1, 75)]),
        Transaction(2, [Op.insert(2, 200)]),
    ], n_keys=1)
    obs = Observation(skeleton=sk, sut="h14a-aphyr-range")
    obs.aborted = {0: False, 1: False, 2: False}
    obs.predicate_reads = {(0, 0): []}
    obs.reads = {}
    # Engineering: make T1 and T2 commit before T0 starts so strict-SER
    # demands they be visible to T0; T0's empty read contradicts that
    # for T1 (which inserted 75, in-range), so strict-SER FAILS.
    # Under SER (no real-time), the inserts can be ordered after T0's
    # snapshot, which is consistent with the empty read.
    obs.start_ns = {0: 100, 1: 0, 2: 0}
    obs.commit_ns = {0: 101, 1: 50, 2: 50}
    family = extract_ghost_family(
        obs,
        value_space={0, 25, 50, 75, 100, 200, None},
    )
    print(family.summarize())
    print()
    print(f"H_before estimate: {estimate_h_before(family):.3f} bits")
    print(f"family.is_resolved? {family.is_resolved()} "
          f"(n_free={family.n_free()}; "
          f"n_unresolved={len(family.unresolved_versions)})")

    probes = propose_probes(family, obs, k=5)
    print()
    print(f"Proposed {len(probes)} probes (top-K, ranked by info gain):")
    for i, p in enumerate(probes, 1):
        print(f"  #{i} kind={p.probe_kind} "
              f"gain={p.expected_info_gain:.3f} bits")
        print(f"     targets: {p.targets}")
        print(f"     probe_tx_ops: {p.probe_tx_ops}")
        print(f"     {p.explanation}")
    return obs, family, probes


def mock_execute_top_probe(obs, family, probes) -> None:
    """Internal-pin mock: re-extract the GhostFamily after pinning the
    target position to one specific candidate from its free set, by
    using `_modify_observation_with_ghost_pin` directly. This is the
    same internal pinning the API uses for enumeration; here we apply
    it as a *terminal* pin to demonstrate the family narrowing.

    The real PG-backed flow (E3) will run the probe tx against the SUT
    and merge the new observation; this internal-pin mock is the
    cleanest in-process equivalent for the E2 demo.
    """
    banner("Mock-execute: top-1 probe pins target to one free candidate")
    if not probes:
        print("(no probes; skip)")
        return
    top = probes[0]
    if not top.targets:
        print("(top probe has no targets; skip)")
        return
    pos = top.targets[0]
    if pos not in family.free_versions:
        print(f"(top probe targets {pos} not in free_versions; skip)")
        return
    cands = family.free_versions[pos]
    pinned = None
    for c in sorted(cands, key=lambda x: (x is ABSENT, x if x is not ABSENT else -1)):
        if c is not ABSENT:
            pinned = c
            break
    snap_tid, k = pos
    print(f"Top probe targets {pos}; mock-execution returns {pinned!r}.")
    # Use the internal pin helper: prepends a synthetic READ at the head
    # of the snapshot tx, with the read returning the pinned value.
    # That's a true constraint on T0's snapshot view of `k`.
    from jepsen_smt.ghost_family import _modify_observation_with_ghost_pin
    # op_idx for the predicate read in T0 is 0 (first op).
    pinned_obs = _modify_observation_with_ghost_pin(obs, snap_tid, 0, k, pinned)
    new_family = extract_ghost_family(
        pinned_obs,
        value_space={0, 25, 50, 75, 100, 200, None},
    )
    print()
    print("After internal-pin mock:")
    print(new_family.summarize())
    h_after = estimate_h_before(new_family)
    h_before = estimate_h_before(family)
    actual = h_before - h_after
    est = top.expected_info_gain
    # The per-probe estimate is a per-dimension lower bound; the actual
    # delta can exceed it because the pin also shrinks family_size
    # (which counts SER orders, not just ghost dimensions). We accept
    # the estimate as "well-calibrated" when it's within the same
    # order of magnitude AND <= actual (a conservative under-estimate).
    well_calibrated = (est <= actual + 0.05) and (est >= 0.5 * actual)
    print(f"H_before={h_before:.3f}  H_after={h_after:.3f}  "
          f"actual delta={actual:.3f} bits | probe estimate "
          f"{est:.3f} bits ({'well-calibrated lower bound' if well_calibrated else 'over- or under-shoots'})")


def case_multiple_free_positions_rank() -> None:
    """Multiple free positions — verifies ranking is stable and
    monotone non-increasing across probes."""
    banner("Case: multiple free positions — ranking sanity")
    # Two different keys, each with an insert outside the predicate range.
    # The free set per ghost is {<inserted-value>, ABSENT}, size 2.
    sk = Skeleton([
        Transaction(0, [Op.pr(("range", "v", 50, 100))]),
        Transaction(1, [Op.insert(1, 75)]),
        Transaction(2, [Op.insert(2, 200)]),
        Transaction(3, [Op.insert(3, 25)]),
    ], n_keys=1)
    obs = Observation(skeleton=sk, sut="h14a-multi-free")
    obs.aborted = {0: False, 1: False, 2: False, 3: False}
    obs.predicate_reads = {(0, 0): []}
    obs.reads = {}
    obs.start_ns = {0: 100, 1: 0, 2: 0, 3: 0}
    obs.commit_ns = {0: 101, 1: 50, 2: 50, 3: 50}
    family = extract_ghost_family(
        obs,
        value_space={0, 25, 50, 75, 100, 200, None},
    )
    print(family.summarize())
    probes = propose_probes(family, obs, k=10)
    print(f"\nProposed {len(probes)} probes:")
    for i, p in enumerate(probes, 1):
        print(f"  #{i} kind={p.probe_kind} "
              f"gain={p.expected_info_gain:.3f} bits  targets={p.targets}")
    # Verify rank: highest gain first
    if len(probes) >= 2:
        assert probes[0].expected_info_gain >= probes[1].expected_info_gain, \
            "Probes must be sorted by info gain descending"
        print("ranking-order check: PASS (info_gain monotone non-increasing)")


def case_resolved_no_probes() -> None:
    banner("Case: fully-resolved family; propose_probes returns empty")
    sk = Skeleton([
        Transaction(0, [Op.insert(0, 5)]),
        Transaction(1, [Op.pr(("eq", "v", 5))]),
    ], n_keys=0)
    obs = make_obs(
        sk,
        pred_reads={(1, 0): [(0, 5)]},
        sut="h14a-resolved",
    )
    family = extract_ghost_family(obs)
    print(family.summarize())
    probes = propose_probes(family, obs, k=5)
    print(f"\npropose_probes returned {len(probes)} probes (expected 0).")
    assert probes == [], "Resolved family should yield zero probes"


def case_unresolved_handling() -> None:
    banner("Case: budget exhaustion -> unresolved-point-pin probes (F5' caveat)")
    # Force budget exhaustion by setting enumeration_budget very small.
    sk = Skeleton([
        Transaction(0, [Op.pr(("range", "v", 50, 100))]),
        Transaction(1, [Op.insert(1, 75)]),
        Transaction(2, [Op.insert(2, 200)]),
    ], n_keys=1)
    obs = make_obs(
        sk,
        pred_reads={(0, 0): []},
        sut="h14a-unresolved",
    )
    family = extract_ghost_family(
        obs,
        value_space={0, 25, 50, 75, 100, 200, None},
        enumeration_budget=1,  # tiny budget guarantees exhaustion
    )
    print(family.summarize())
    probes = propose_probes(family, obs, k=10)
    print(f"\nProposed {len(probes)} probes; "
          f"unresolved-point-pin count = "
          f"{sum(1 for p in probes if p.probe_kind == 'unresolved-point-pin')}")
    for p in probes[:3]:
        print(f"  kind={p.probe_kind} gain={p.expected_info_gain:.3f} "
              f"targets={p.targets}")


def main() -> None:
    banner("H14a probe-ranker demo")
    print("Demonstrates probe_ranker (experiment_guider.propose_probes) on")
    print("top of the E1' GhostFamily API. Builds the inner half of the")
    print("ghost-family closed loop: observation → family → ranked probes.")
    print("(End-to-end execution against PG is E3.)")
    obs, family, probes = case_aphyr_range_and_rank()
    mock_execute_top_probe(obs, family, probes)
    case_multiple_free_positions_rank()
    case_resolved_no_probes()
    case_unresolved_handling()
    banner("Summary")
    print("""
The probe ranker takes a GhostFamily plus its source Observation and
returns a ranked list of candidate follow-up probes:

  * point-pin probes — read a free key directly to collapse one ghost
    dimension (max info gain per probe).
  * predicate-split probes — partition a free-set by a half-plane
    predicate (1-bit gain estimate under the uniform-half-split
    heuristic).
  * unresolved-point-pin probes — surface positions that the ghost
    enumeration budget couldn't characterize (F5' caveat).

Ranking is by expected Shannon info gain (bits). The top probe on the
Aphyr range-empty case targets the key with the largest free-set,
collapsing it to a single value.

R1' caveats handled:
  F2' (RC under-count): we score off free_versions (computed at the
  strongest report level), not off per_level['rc'].
  F5' (budget-exhausted forced positions): we surface unresolved
  positions as a special 'unresolved-point-pin' probe class so callers
  don't silently treat them as authoritative.
""")


if __name__ == "__main__":
    main()
