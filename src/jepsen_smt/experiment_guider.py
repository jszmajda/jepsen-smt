"""Experiment guider — probe ranker for narrowing a GhostFamily (H14a).

Phase 2, Team E, Round 2 (post-R2 rework). Builds on E1'
`extract_ghost_family`. Given a `GhostFamily` plus the underlying
`Observation`, propose a ranked list of follow-up probes that, if
executed against the SUT, are expected to narrow the family.

Concept
-------
Each ghost position `(snap_tid, k)` with `|free_versions| > 1` is a
dimension of family freedom. A probe that resolves that dimension
*could* collapse the family by `log2(m)` bits, where `m` is the
dimension's candidate count. We rank all candidate probes by a
**best-effort approximate** information-gain estimate (Shannon entropy
reduction under independence + uniformity assumptions) and emit the
top-K with `schedule_events` ready for `run_postgres_scheduled`.

The estimate is NOT a lower bound. Under correlated ghost positions
(when `family_size < product_pos(|free_versions[pos]|)`) the per-dim
estimate `log2(m)` can OVERSHOOT the actual expected delta, because
the family has fewer surviving combinations than independence implies.
Conversely, under the simple "probe-after-all-commits" schedule that
this module emits, a probe tx running as a fresh transaction at the
end may resolve nothing about the snapshot view of T0 — so the
estimate also overshoots actual delta in that direction. Treat the
gain as an *approximate ranking signal*, not a guarantee.

R2 rework note: the `attach_probe_to_skeleton` helper produces a
schedule-faithful (skeleton, schedule) pair so callers don't trip
on `IndexError` when invoking `run_postgres_scheduled` (R2 finding
F-C).

Probe types
-----------
1. **point-pin**: a synthesized point read of a free `(snap_tid, k)`
   position. Expected info gain ≈ `log2(|free_versions[(snap_tid, k)]|)`.
2. **predicate-split**: a predicate read whose result set partitions the
   largest free-set's candidates. Expected info gain ≈
   `min(log2(|free|), log2(m_numeric+1))` bits (a predicate read can
   return up to `m_numeric+1` distinct outcomes — `m` numeric values
   plus ABSENT — capped by the all-info `log2(|free|)`). We emit a
   `('lt', 'v', X)` predicate centered on the median of the free-set's
   numeric candidates.
3. **real-time-inject**: deferred to E3 — emitted as a stub when no
   point-pin / predicate-split is available, so the API surface is
   complete; not scored as info-gain-positive here.

R1' caveat handling
-------------------
F2' (medium): `_candidate_filter` excludes predicate-matching values
unconditionally, so `per_level[(*,*,'rc')]` silently undercounts RC-valid
candidates. We therefore do NOT use RC-only `per_level` data when
scoring point-pins; we score off `free_versions` (computed at the
strongest level the obs accepts) which is not affected by the RC-only
under-count.

F5' (medium): budget-exhausted positions can route to `forced_versions`
based on truncated-prefix data. Before treating any forced position as
"already resolved" (and therefore not worth probing), we check
`unresolved_versions`. If a position appears in `unresolved_versions`,
we surface it as a `point-pin` probe of kind "unresolved" so the caller
can investigate.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

from .ghost_family import ABSENT, GhostFamily
from .harness import Observation
from .model import Op, OpKind, Skeleton, Transaction


# ---------- Public dataclass ----------


@dataclass
class Probe:
    """A single proposed probe to narrow the GhostFamily.

    Attributes
    ----------
    schedule_events
        List of events ready for `run_postgres_scheduled`. Each event is
        a tuple of one of:
            ("begin", tid)
            ("op", tid, op_idx)
            ("commit", tid)
            ("rollback", tid)
        The schedule names a fresh `tid` (one beyond the last existing
        tid in the original observation's skeleton) for the probe tx.
        Callers should NOT pass `(obs.skeleton, probe.schedule_events)`
        directly to the harness — that raises `IndexError` because the
        probe tid is out of range in `obs.skeleton.transactions`. Use
        `attach_probe_to_skeleton(obs, probe)` to get a matched
        `(skeleton, schedule)` pair (R2 finding F-C).
    expected_info_gain
        Best-effort approximate entropy reduction in bits. Higher is
        better, but NOT a lower bound — under correlated ghost
        positions or under the naive after-all-commits schedule the
        actual delta can be less than this estimate. See module
        docstring for R2 F-A/F-B framing.
    explanation
        Human-readable explanation of why this probe is being proposed.
    probe_kind
        One of "point-pin", "predicate-split", "real-time-inject",
        "unresolved-point-pin" (special class for budget-exhausted
        positions; same shape as point-pin but the position is unresolved
        rather than free).
    targets
        List of `(snap_tid, k)` ghost positions this probe addresses.
    probe_tx_ops
        The `Op` list comprising the probe transaction. The caller can
        append this as a new transaction to the original skeleton when
        running against PG.
    """

    schedule_events: list
    expected_info_gain: float
    explanation: str
    probe_kind: str
    targets: list[tuple[int, int]]
    probe_tx_ops: list = field(default_factory=list)


# ---------- Probe construction helpers ----------


def _next_free_tid(obs: Observation) -> int:
    return obs.skeleton.n_txns


def _existing_schedule_template(obs: Observation, probe_tid: int,
                                snap_tid: int) -> list:
    """Build a schedule that runs every existing tx in tid-order, then
    runs the probe tx after the snap_tid commits but before any other
    later commits. For the demo, simpler: run all existing txs to
    completion in tid order, then run the probe tx last.

    For E2 we do the simpler form: existing txs sequenced, probe tx at
    the end. E3 will refine into snapshot-aligned scheduling.
    """
    events: list = []
    n = obs.skeleton.n_txns
    for tid in range(n):
        events.append(("begin", tid))
        for j, op in enumerate(obs.skeleton.transactions[tid].ops):
            events.append(("op", tid, j))
        if obs.aborted.get(tid):
            events.append(("rollback", tid))
        else:
            events.append(("commit", tid))
    # Probe tx runs last.
    events.append(("begin", probe_tid))
    return events


def _close_probe(events: list, probe_tid: int, n_probe_ops: int) -> list:
    out = list(events)
    for j in range(n_probe_ops):
        out.append(("op", probe_tid, j))
    out.append(("commit", probe_tid))
    return out


# ---------- Information-gain scoring ----------


def _h_before(family: GhostFamily) -> float:
    """Family entropy estimate in bits (Shannon, uniform assumption).

    Best-effort approximate estimate. When `family_size` is available
    we use `log2(family_size)` directly. Otherwise we fall back to
    `sum(log2(|free_versions[pos]|))` — i.e. the independence cap.
    Per R2 finding F-A: per-dim independence is not a guarantee; the
    estimate can over- or under-estimate when ghost positions are
    correlated through SER ordering.
    """
    if family.family_size is not None and family.family_size > 0:
        return math.log2(family.family_size)
    h = 0.0
    for cands in family.free_versions.values():
        if len(cands) > 1:
            h += math.log2(len(cands))
    return h


def _point_pin_info_gain(family: GhostFamily, pos: tuple[int, int]) -> float:
    """Info gain estimate: a point-pin at position `pos` collapses
    `|free_versions[pos]|` candidates to 1. Under independence-of-
    dimensions, that's `log2(m)` bits.

    This is a best-effort approximate estimate. Under correlated ghost
    positions (when family_size < product(|free|) and correlation is
    asymmetric), the actual expected delta can be strictly less than
    `log2(m)` — i.e. the estimate can *overshoot*. R2 finding F-A
    worked example: free positions both with m=2 but only 3 of 4
    combinations SER-consistent gives expected delta ≈ 0.918 bits while
    the per-dim estimate is 1.000 bits.
    """
    m = len(family.free_versions.get(pos, set()))
    if m <= 1:
        return 0.0
    return math.log2(m)


def _predicate_split_info_gain(family: GhostFamily,
                               pos: tuple[int, int]) -> float:
    """Info gain estimate for a predicate read over the free set
    at position `pos`. A predicate read on a single key with m numeric
    candidates can return up to `m+1` distinct outcomes (m values plus
    ABSENT), so the achievable info gain is up to `log2(m+1)` bits,
    capped by the all-info bound `log2(|free|)`. R2 finding F-D
    rework: the previous `min(1.0, log2(m))` cap systematically
    under-ranked predicate reads. Still a best-effort approximate
    estimate (callers shouldn't read it as a guarantee — see module
    docstring).
    """
    free_size = len(family.free_versions.get(pos, set()))
    if free_size <= 1:
        return 0.0
    # Numeric candidates that could distinguish themselves via a
    # half-plane predicate; +1 for ABSENT outcome.
    m_numeric = sum(
        1 for c in family.free_versions[pos]
        if c is not ABSENT and isinstance(c, int)
    )
    if m_numeric < 1:
        # No predicate-based partition possible (only ABSENT in free).
        return 0.0
    achievable = math.log2(m_numeric + 1)
    upper = math.log2(free_size)
    return min(upper, achievable)


# ---------- Probe builders ----------


def _build_point_pin_probe(family: GhostFamily, obs: Observation,
                           pos: tuple[int, int],
                           kind: str = "point-pin") -> Probe:
    """A point-pin probe is a single-op probe tx: read key `k`. The
    schedule places it after all existing txs commit, so the probe sees
    the post-history state. For the H14a demo this surfaces enough info
    to collapse the ghost dimension if writes/inserts to that key fix
    the value. For tighter snapshot-aligned probing, E3 will refine the
    schedule to begin the probe tx between specific commits."""
    snap_tid, k = pos
    probe_tid = _next_free_tid(obs)
    probe_op = Op.r(k)
    events = _existing_schedule_template(obs, probe_tid, snap_tid)
    events = _close_probe(events, probe_tid, n_probe_ops=1)
    if kind == "unresolved-point-pin":
        cands_desc = "[unresolved — budget exhausted]"
        gain = 0.0
        expl = (
            f"point-pin probe of key {k} (snapshot of T{snap_tid}). "
            f"This position is in unresolved_versions (R1' F5': budget "
            f"exhausted before any candidate accepted at report level "
            f"{family.report_level!r}); we surface it as a probe so the "
            f"caller can investigate even though no info-gain estimate is "
            f"meaningful."
        )
    else:
        cands = family.free_versions.get(pos, set())
        pretty = sorted(
            ("ABSENT" if v is ABSENT else repr(v)) for v in cands
        )
        cands_desc = "{" + ", ".join(pretty) + "}"
        gain = _point_pin_info_gain(family, pos)
        expl = (
            f"point-pin probe of key {k} (snapshot of T{snap_tid}); "
            f"{len(cands)} free candidates {cands_desc} "
            f"=> approx {gain:.2f} bits info gain"
        )
    return Probe(
        schedule_events=events,
        expected_info_gain=gain,
        explanation=expl,
        probe_kind=kind,
        targets=[pos],
        probe_tx_ops=[probe_op],
    )


def _build_predicate_split_probe(family: GhostFamily, obs: Observation,
                                 pos: tuple[int, int]) -> Optional[Probe]:
    """A predicate-split probe: ('lt', 'v', X) where X is the median of
    the free-set's numeric candidates. If the free set contains <2
    numeric candidates, we punt (return None — the point-pin probe is
    strictly stronger for tiny dimensions anyway)."""
    snap_tid, k = pos
    cands = family.free_versions.get(pos, set())
    numeric = sorted(c for c in cands if c is not ABSENT
                     and isinstance(c, int))
    if len(numeric) < 2:
        return None
    median = numeric[len(numeric) // 2]
    pred = ("lt", "v", median)
    probe_tid = _next_free_tid(obs)
    probe_op = Op.pr(pred)
    events = _existing_schedule_template(obs, probe_tid, snap_tid)
    events = _close_probe(events, probe_tid, n_probe_ops=1)
    gain = _predicate_split_info_gain(family, pos)
    pretty = sorted(("ABSENT" if v is ABSENT else repr(v)) for v in cands)
    expl = (
        f"predicate-split probe pr('lt','v',{median}) targeting "
        f"snapshot of T{snap_tid}, key {k}; "
        f"free candidates {{{', '.join(pretty)}}} split around v={median} "
        f"=> approx {gain:.2f} bits info gain "
        f"(approximate, capped at log2(|free|))"
    )
    return Probe(
        schedule_events=events,
        expected_info_gain=gain,
        explanation=expl,
        probe_kind="predicate-split",
        targets=[pos],
        probe_tx_ops=[probe_op],
    )


# ---------- Skeleton plumbing ----------


def attach_probe_to_skeleton(
    obs: Observation, probe: "Probe"
) -> tuple[Skeleton, list]:
    """Build a (skeleton, schedule) pair where the probe's transaction
    is attached to the skeleton.

    Returns
    -------
    new_skeleton
        Copy of `obs.skeleton` with one extra `Transaction` appended;
        its tid equals the original `obs.skeleton.n_txns`. The probe
        ops are taken from `probe.probe_tx_ops`.
    new_schedule
        Copy of `probe.schedule_events`. The probe's `tid` references
        in the schedule remain valid because the new tid matches
        `obs.skeleton.n_txns`.

    R2 finding F-C rework: previously, callers who fed
    `probe.schedule_events` to `run_postgres_scheduled(obs.skeleton, …)`
    got `IndexError` because the schedule references a `probe_tid =
    obs.skeleton.n_txns` that was out of range in the original
    skeleton's `transactions` list. Use this helper to produce a
    matched (skeleton, schedule) pair.
    """
    probe_tid = obs.skeleton.n_txns
    new_txns = [
        Transaction(tid=tx.tid, ops=list(tx.ops))
        for tx in obs.skeleton.transactions
    ]
    new_txns.append(
        Transaction(tid=probe_tid, ops=list(probe.probe_tx_ops))
    )
    new_sk = Skeleton(transactions=new_txns, n_keys=obs.skeleton.n_keys)
    new_schedule = list(probe.schedule_events)
    return new_sk, new_schedule


def attach_probe_observation(
    obs: Observation, probe: "Probe", probe_read_results: dict
) -> Observation:
    """Build a synthetic Observation that *simulates* running the probe
    against the SUT and merging the resulting reads.

    This is the schedule-faithful in-process equivalent of running the
    probe through `run_postgres_scheduled`: the probe is attached as a
    NEW transaction (not as a synthetic prepended read on T0). The
    augmented observation can then be fed to `extract_ghost_family` to
    measure the actual narrowing the probe would yield.

    R2 finding F-B rework: previously the demo's mock-execute used
    `_modify_observation_with_ghost_pin`, which prepends a synthetic
    READ at op_idx=0 of T0 — pinning T0's *snapshot view*. The emitted
    schedule places the probe as a fresh tx after all commits, which
    reads the *post-history value*, not T0's snapshot. The two
    semantics are not equivalent. This helper aligns the mock-execute
    with the schedule semantics.

    Parameters
    ----------
    obs
        Original observation.
    probe
        The probe whose effects we're simulating.
    probe_read_results
        Maps `(probe_tid, op_idx) -> value` (for point reads) or
        `(probe_tid, op_idx) -> list[(k, v)]` (for predicate reads).
        The caller computes the values that a fresh tx would observe
        against the post-history SUT state.
    """
    new_sk, _schedule = attach_probe_to_skeleton(obs, probe)
    probe_tid = obs.skeleton.n_txns
    new_reads: dict[tuple[int, int], object] = dict(obs.reads)
    new_pred_reads: dict[tuple[int, int], list] = {
        k: list(v) for k, v in obs.predicate_reads.items()
    }
    for (tid, op_idx), val in probe_read_results.items():
        if tid != probe_tid:
            raise ValueError(
                f"probe_read_results refers to tid {tid}; expected "
                f"probe tid {probe_tid}"
            )
        if op_idx >= len(probe.probe_tx_ops):
            raise ValueError(
                f"probe_read_results op_idx {op_idx} out of range for "
                f"probe with {len(probe.probe_tx_ops)} ops"
            )
        op = probe.probe_tx_ops[op_idx]
        if op.kind.name == "READ":
            new_reads[(tid, op_idx)] = val
        elif op.kind.name == "PREDICATE_READ":
            new_pred_reads[(tid, op_idx)] = list(val)
        # Other op kinds (write/insert/delete) don't yield read results.
    new_aborted = dict(obs.aborted)
    new_aborted[probe_tid] = False
    new_start_ns = dict(obs.start_ns)
    new_commit_ns = dict(obs.commit_ns)
    # Probe runs after all existing commits in our naive schedule.
    # I-2 fix: filter out None values from commit_ns (aborted/never-commited
    # txs may have None) before taking max, which previously raised
    # TypeError when any commit_ns value was None.
    non_none_commits = [v for v in new_commit_ns.values() if v is not None]
    last_commit = max(non_none_commits) if non_none_commits else 0
    new_start_ns[probe_tid] = last_commit + 1
    new_commit_ns[probe_tid] = last_commit + 2
    return Observation(
        skeleton=new_sk,
        reads=new_reads,
        predicate_reads=new_pred_reads,
        aborted=new_aborted,
        final_state=dict(obs.final_state),
        start_ns=new_start_ns,
        commit_ns=new_commit_ns,
        sut=obs.sut,
        error=obs.error,
    )


# ---------- Public API ----------


def propose_probes(family: GhostFamily, obs: Observation,
                   k: int = 5) -> list[Probe]:
    """Propose up to `k` probes that, executed against the SUT, are
    expected to narrow the GhostFamily.

    Returns a list of `Probe` objects ranked by `expected_info_gain`
    descending. If the family is fully resolved (no free positions and
    no unresolved positions), returns an empty list.

    R1' caveat handling
    -------------------
    - F5': we check `unresolved_versions` separately. Unresolved positions
      become "unresolved-point-pin" probes (info gain reported as 0.0
      because the underlying truncation makes the estimate meaningless,
      but the probe is surfaced so callers can investigate). Forced
      positions are NOT treated as authoritative — we skip them only
      when they don't appear in `unresolved_versions`.
    - F2': we score point-pin probes off `free_versions` (which lives at
      the report level, computed strict-to-weak), not off RC-only
      `per_level` data which is known to under-count.
    """
    probes: list[Probe] = []

    # 1. Point-pin probes for every free position.
    #    Sort by gain descending — naturally emits largest-dimension
    #    positions first.
    for pos in family.free_versions:
        # F5': skip positions that also appear as unresolved (defensive —
        # by construction these don't co-occur, but be safe).
        if pos in family.unresolved_versions:
            continue
        probes.append(_build_point_pin_probe(family, obs, pos,
                                             kind="point-pin"))

    # 2. Predicate-split probes for free positions with >=2 numeric cands.
    #    These rank below the equivalent point-pin (lower gain) but are
    #    emitted so callers see both options.
    for pos in family.free_versions:
        if pos in family.unresolved_versions:
            continue
        sp = _build_predicate_split_probe(family, obs, pos)
        if sp is not None:
            probes.append(sp)

    # 3. Unresolved positions (F5'). Surface even though gain is unknown.
    for pos in family.unresolved_versions:
        probes.append(_build_point_pin_probe(family, obs, pos,
                                             kind="unresolved-point-pin"))

    # 4. Sort by info gain descending; stable so equal-gain probes keep
    #    insertion order (point-pin before predicate-split before unresolved).
    probes.sort(key=lambda p: -p.expected_info_gain)

    return probes[:k]


def estimate_h_before(family: GhostFamily) -> float:
    """Public wrapper around the family-entropy estimate."""
    return _h_before(family)
