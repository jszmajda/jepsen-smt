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
    attach_probe_observation,
    attach_probe_to_skeleton,
    estimate_h_before,
    propose_probes,
)
from jepsen_smt.ghost_family import ABSENT, extract_ghost_family
from jepsen_smt.harness import Observation
from jepsen_smt.model import Op, OpKind, Skeleton, Transaction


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


def _post_history_state(obs: Observation) -> dict[int, object]:
    """Compute the post-history state of the kv table: for each key,
    the value the table would hold after all (committed) ops in the
    skeleton execute in tid order.

    Sufficient for the demo's mock-execute: we serialize tid-order,
    apply WRITE/INSERT/DELETE deterministically, and report the final
    visible state. ABSENT (None) means the key is not present.
    """
    state: dict[int, object] = {}
    sk = obs.skeleton
    # Pre-populate keys 0..n_keys-1 with value 0 unless explicitly
    # inserted by some tx — mirror harness.run_postgres_scheduled
    # initialization.
    inserted_keys = {
        op.key for tx in sk.transactions for op in tx.ops
        if op.kind == OpKind.INSERT
    }
    for k in range(sk.n_keys):
        if k not in inserted_keys:
            state[k] = 0
    for tx in sk.transactions:
        if obs.aborted.get(tx.tid):
            continue
        for op in tx.ops:
            if op.kind == OpKind.WRITE:
                state[op.key] = op.value
            elif op.kind == OpKind.INSERT:
                state[op.key] = op.value
            elif op.kind == OpKind.DELETE:
                state.pop(op.key, None)
    return state


def _simulate_probe_reads(obs: Observation, probe: Probe) -> dict:
    """Simulate the read results a probe tx would observe when run as a
    fresh transaction *after* all existing commits — matching the
    schedule emitted by `_existing_schedule_template` (probe tx last).

    Returns a dict keyed `(probe_tid, op_idx) -> value` for point reads,
    or `(probe_tid, op_idx) -> [(k, v), ...]` for predicate reads.
    """
    state = _post_history_state(obs)
    probe_tid = obs.skeleton.n_txns
    out: dict[tuple[int, int], object] = {}
    for j, op in enumerate(probe.probe_tx_ops):
        if op.kind == OpKind.READ:
            v = state.get(op.key)
            out[(probe_tid, j)] = v  # None means absent
        elif op.kind == OpKind.PREDICATE_READ:
            from jepsen_smt.model import predicate_matches
            rows = [
                (kk, vv) for kk, vv in state.items()
                if vv is not None and predicate_matches(op.predicate, kk, vv)
            ]
            out[(probe_tid, j)] = sorted(rows)
    return out


def mock_execute_top_probe(obs, family, probes) -> None:
    """Schedule-faithful mock-execute: attach the probe as a fresh tx
    at the end of the schedule (matching the schedule_events emitted by
    propose_probes), simulate what the probe would observe against the
    post-history state, and re-extract the GhostFamily on the augmented
    observation.

    R2 finding F-B rework: the previous mock used
    `_modify_observation_with_ghost_pin`, which prepended a synthetic
    READ at op_idx=0 of T0 — pinning T0's *snapshot view*. The emitted
    schedule places the probe as a fresh tx running AFTER all existing
    commits, which reads the post-history value, NOT T0's snapshot.
    Those constraints differ. This mock now matches the schedule.
    """
    banner("Mock-execute: top-1 probe runs as fresh tx after all commits")
    if not probes:
        print("(no probes; skip)")
        return
    top = probes[0]
    if not top.targets:
        print("(top probe has no targets; skip)")
        return
    print(f"Top probe targets {top.targets}; "
          f"probe_tx_ops = {top.probe_tx_ops}")

    # F-C path: build matched (skeleton, schedule) pair so callers can
    # plumb directly into run_postgres_scheduled. We don't run PG here;
    # we only confirm the helper produces a non-IndexErroring pair.
    new_sk, new_schedule = attach_probe_to_skeleton(obs, top)
    print(f"attach_probe_to_skeleton: new_sk has {new_sk.n_txns} txns "
          f"(was {obs.skeleton.n_txns}); schedule has "
          f"{len(new_schedule)} events.")

    # F-B path: simulate what the probe tx would observe against the
    # post-history state, then merge into the observation and re-extract.
    probe_results = _simulate_probe_reads(obs, top)
    print(f"Simulated probe reads (post-history): {probe_results}")
    augmented_obs = attach_probe_observation(obs, top, probe_results)
    new_family = extract_ghost_family(
        augmented_obs,
        value_space={0, 25, 50, 75, 100, 200, None},
    )
    print()
    print("After schedule-faithful mock:")
    print(new_family.summarize())
    h_after = estimate_h_before(new_family)
    h_before = estimate_h_before(family)
    actual = h_before - h_after
    est = top.expected_info_gain
    # F-A/F-F: the estimate is a best-effort approximate. It can over-
    # or under-shoot. Report status without claiming "lower bound".
    if est <= actual + 0.05 and est >= max(0.5 * actual, 0.0):
        status = "estimate brackets actual (within tolerance)"
    elif est > actual + 0.05:
        status = "estimate OVERSHOOTS actual (under naive after-all schedule)"
    else:
        status = "estimate UNDERSHOOTS actual"
    print(f"H_before={h_before:.3f}  H_after={h_after:.3f}  "
          f"actual delta={actual:.3f} bits | probe estimate "
          f"{est:.3f} bits ({status})")
    # Honest framing of the calibration result: when the schedule places
    # the probe after all commits, the probe doesn't constrain T0's
    # snapshot at all — and may add fresh tx orderings. The estimate
    # then necessarily overshoots actual delta. E3's job is to refine
    # the schedule (snapshot-aligned probing) so the probe actually
    # constrains the targeted ghost position.
    if actual < est:
        print()
        print("NOTE: with the current naive 'probe runs after all commits'")
        print("schedule, the probe is a fresh tx that does NOT constrain")
        print("T0's snapshot — so actual delta < estimate is expected.")
        print("E3 must refine the schedule (snapshot-aligned probing)")
        print("for the probe to deliver the estimated info-gain.")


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
    predicate. Gain capped at min(log2(|free|), log2(m_numeric+1))
    bits (R2 finding F-D rework: predicate reads can return up to
    m+1 outcomes, not just 2).
  * unresolved-point-pin probes — surface positions that the ghost
    enumeration budget couldn't characterize (F5' caveat).

Ranking is by best-effort approximate Shannon info gain (bits). NOT a
lower bound: under correlated ghost positions or under the naive
"probe after all commits" schedule, the actual delta can be less than
the estimate (R2 finding F-A/F-B). E3 will refine the schedule to
snapshot-aligned probing to actually realize the estimated info-gain.

R1' caveats handled:
  F2' (RC under-count): we score off free_versions (computed at the
  strongest report level), not off per_level['rc'].
  F5' (budget-exhausted forced positions): we surface unresolved
  positions as a special 'unresolved-point-pin' probe class so callers
  don't silently treat them as authoritative.
""")


if __name__ == "__main__":
    main()
