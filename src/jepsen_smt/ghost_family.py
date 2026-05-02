"""GhostFamily API (H12).

A first-class output that exposes the family-of-DSGs implicit in E13's
SMT encoding when the observation contains predicate reads that admit
multiple invisible-version assignments.

Concept
-------
A predicate-read returning a row set R only constrains keys whose
`(k, v)` pair appears in R. Keys that *could have matched* the
predicate but are absent from R have an undetermined visible value at
the snapshot the read came from — they are *ghost positions*.

For each ghost position `(snapshot_tid, key)`, the value is somewhere
in:
    candidate value-space ∪ {UNBORN, DEAD-ish (i.e. absent)}

The ghost-family is the cross product of allowed values per ghost
position, intersected with all the cross-tx ordering and read-from
constraints E13's encoder builds.

We expose:
- `forced_versions[(snapshot_tid, k)] = v` — value(s) the family pins
  uniquely.
- `free_versions[(snapshot_tid, k)] = {v1, v2, …}` — enumerated
  candidates that are each individually consistent with the rest of the
  observation (the "free" dimensions of the family).
- `consistent_with[level] = bool` — per-level family acceptance, mirrors
  `inference.classify().per_model`.
- `family_size` — SER-projected count from `counting.count_ser_orders`,
  or `None` if the call wasn't tractable / wasn't run.

Implementation strategy
-----------------------
**Bounded enumeration.** For each ghost position and each candidate
value, build a synthetic modified observation that pins the ghost
read explicitly (point read of `key` at `snapshot_tid` returning
`candidate`). Run `inference.classify`; if any level passes, the
candidate is *consistent* with the family.

This is NOT symbolic — it's an outer enumeration over candidates that
re-uses E13's encoder as a black-box per-candidate consistency check.
It's intentionally weaker than true symbolic free-set characterization
via Z3, but it's sufficient for the H12 demo and easy to cross-validate
against `inference.classify`.

The "auto-derive value-space" mode walks the observation collecting
every value referenced (in writes, reads, predicate-read result sets,
and predicate constants), plus `{0, 1, UNBORN}`.

Limitations (to be hammered by the red-team, by design)
------------------------------------------------------
- Bounded enumeration: candidates outside the value-space are not
  considered, so `free_versions` may *under-count* freedom.
- `is_resolved()` returning True does NOT imply uniqueness in the open
  universe — it only means within the bounded value-space exactly one
  candidate was consistent.
- For ghost positions on initially-populated keys, the synthetic
  point-read pins the value; for insertable keys, the synthetic read
  pins to `None` to mean "absent" (which both `check_*` paths handle
  via the existing absent-key-read semantics).
- The encoder is treated as black-box; correctness of `consistent_with`
  depends on the encoder being sound (Phase 1 substrate work).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from .harness import Observation
from .inference import classify
from .model import (
    Op,
    OpKind,
    Predicate,
    Skeleton,
    Transaction,
    predicate_matches,
)


# Sentinel meaning "the row is absent at this snapshot." We use Python
# `None` to make the synthetic point-read shape match `obs.reads`
# semantics (which use None to mean absent / unborn).
ABSENT = None


@dataclass
class GhostFamily:
    """Family-of-DSGs description for an Observation with predicate reads."""

    # (snapshot_tid, key) -> uniquely consistent value (int or ABSENT/None).
    forced_versions: dict[tuple[int, int], object] = field(default_factory=dict)

    # (snapshot_tid, key) -> set of consistent candidate values.
    free_versions: dict[tuple[int, int], set] = field(default_factory=dict)

    # level name -> acceptance bool (mirrors inference.classify().per_model).
    consistent_with: dict[str, bool] = field(default_factory=dict)

    # SER-projected count of consistent serial orders, or None if not run /
    # not tractable.
    family_size: Optional[int] = None

    # Diagnostic notes (auto-derived value-space, intractability flags, etc.).
    notes: list[str] = field(default_factory=list)

    # ---------- API ----------

    def is_resolved(self) -> bool:
        """True iff every ghost position has a unique consistent value
        in the bounded enumeration. (Note: this does NOT imply universal
        uniqueness in the open value universe — see module docstring.)"""
        return len(self.free_versions) == 0

    def n_free(self) -> int:
        """Total number of free ghost positions."""
        return len(self.free_versions)

    def summarize(self) -> str:
        """Human-readable one-screen summary."""
        lines = ["GhostFamily:"]
        if self.forced_versions:
            lines.append(f"  forced ({len(self.forced_versions)}):")
            for (tid, k), v in sorted(self.forced_versions.items()):
                vstr = "ABSENT" if v is ABSENT else repr(v)
                lines.append(f"    snapshot of T{tid}, key {k} -> {vstr}")
        else:
            lines.append("  forced: (none)")
        if self.free_versions:
            lines.append(f"  free ({len(self.free_versions)}):")
            for (tid, k), cands in sorted(self.free_versions.items()):
                pretty = sorted(
                    cands,
                    key=lambda x: (x is ABSENT, x if x is not ABSENT else 0),
                )
                pretty = ["ABSENT" if v is ABSENT else repr(v) for v in pretty]
                lines.append(
                    f"    snapshot of T{tid}, key {k} -> {{{', '.join(pretty)}}}"
                )
        else:
            lines.append("  free: (none)")
        lines.append("  consistent_with:")
        for lvl, ok in self.consistent_with.items():
            mark = "PASS" if ok else "FAIL"
            lines.append(f"    {mark} {lvl}")
        if self.family_size is not None:
            lines.append(f"  family_size (SER orders): {self.family_size}")
        else:
            lines.append("  family_size: not computed")
        if self.notes:
            lines.append("  notes:")
            for n in self.notes:
                lines.append(f"    - {n}")
        return "\n".join(lines)


# ---------- Helpers ----------


def _all_keys_in_observation(obs: Observation) -> set[int]:
    """All keys that appear in any op or any predicate-read result."""
    keys: set[int] = set()
    sk = obs.skeleton
    for tx in sk.transactions:
        for op in tx.ops:
            if op.key is not None:
                keys.add(op.key)
    for rows in obs.predicate_reads.values():
        for (k, _v) in rows:
            keys.add(k)
    # Initially-populated keys: 0..n_keys-1 (PG-style `kv` row universe).
    for k in range(sk.n_keys):
        keys.add(k)
    return keys


def _auto_value_space(obs: Observation) -> set:
    """Walk the observation and collect every integer value referenced."""
    vs: set = {0, 1}
    sk = obs.skeleton
    for tx in sk.transactions:
        for op in tx.ops:
            if op.value is not None:
                vs.add(op.value)
            pred = op.predicate
            if pred is not None:
                # Predicate constants: ('eq'|'neq'|'gt'|'lt', f, v),
                # ('range', f, lo, hi), ('in_set', f, (v1,...)).
                if pred[0] in ("eq", "neq", "gt", "lt"):
                    vs.add(pred[2])
                elif pred[0] == "range":
                    vs.add(pred[2])
                    vs.add(pred[3])
                    # Add a representative interior point if range is wide.
                    if pred[2] + 1 < pred[3]:
                        vs.add((pred[2] + pred[3]) // 2)
                elif pred[0] == "in_set":
                    for x in pred[2]:
                        vs.add(x)
    for v in obs.reads.values():
        if v is not None:
            vs.add(v)
    for rows in obs.predicate_reads.values():
        for (_k, v) in rows:
            if v is not None:
                vs.add(v)
    # Always include ABSENT (None) as a candidate (key not present at the
    # snapshot, i.e. unborn or deleted).
    vs.add(ABSENT)
    return vs


def _is_insertable(sk: Skeleton, k: int) -> bool:
    """True iff some tx INSERTs k or k is outside [0, n_keys)."""
    if k < 0 or k >= sk.n_keys:
        return True
    for tx in sk.transactions:
        for op in tx.ops:
            if op.kind == OpKind.INSERT and op.key == k:
                return True
    return False


def _ghost_positions(obs: Observation) -> list[tuple[int, int, int, Predicate, set]]:
    """Identify ghost positions implied by every predicate-read.

    Returns a list of (snapshot_tid, op_idx, key, predicate, observed_keys)
    tuples. `observed_keys` is the set of keys present in the result so
    we can skip them. A ghost position is a key the predicate *might*
    match (i.e. could match for some value in the bounded value-space)
    but that's absent from the result.
    """
    sk = obs.skeleton
    out: list[tuple[int, int, int, Predicate, set]] = []
    all_keys = _all_keys_in_observation(obs)
    for (tid, op_idx), rows in obs.predicate_reads.items():
        if obs.aborted.get(tid, False):
            continue
        op = sk.transactions[tid].ops[op_idx]
        if op.predicate is None:
            continue
        observed_keys = {k for (k, _v) in rows}
        for k in sorted(all_keys):
            if k in observed_keys:
                continue
            out.append((tid, op_idx, k, op.predicate, observed_keys))
    return out


def _candidate_filter(predicate: Predicate, k: int, candidate) -> bool:
    """Is `candidate` a *plausible* value for ghost (snapshot, k) given
    that the predicate-read result set excluded k? A row at (k, candidate)
    is plausible-as-ghost iff:
      - candidate is ABSENT (key unborn / dead), OR
      - candidate is a concrete value AND the predicate does NOT match
        (k, candidate) — because if it did match, the row would be in
        the observed result set.

    A candidate that *does* match the predicate is by construction
    *not* the actual ghost value (the row would have been observed).
    But we still test it through the encoder to confirm: if the encoder
    rejects, that's a soundness sanity check; if it accepts, that's a
    flag worth reporting.
    """
    if candidate is ABSENT:
        return True
    return not predicate_matches(predicate, k, candidate)


def _modify_observation_with_ghost_pin(
    obs: Observation,
    snapshot_tid: int,
    op_idx: int,
    key: int,
    candidate,
) -> Observation:
    """Build a synthetic modified Observation that pins the ghost at
    (snapshot_tid, key) to `candidate`.

    Strategy: append a new READ op to the skeleton's snapshot_tid
    transaction (right after `op_idx`), and add a corresponding entry
    to obs.reads. This forces the encoder to require `candidate` as the
    visible value at snapshot_tid for key `key` (modulo the levels'
    snapshot semantics — for SER and SI the per-tx reads are required
    to all come from the same snapshot, which is precisely the property
    we want to exercise).

    Returns a fresh Observation; the original is not mutated.
    """
    new_sk = Skeleton(
        transactions=[
            Transaction(
                tid=tx.tid,
                ops=list(tx.ops),
            )
            for tx in obs.skeleton.transactions
        ],
        n_keys=obs.skeleton.n_keys,
    )
    # Insert the synthetic READ immediately after the predicate-read op.
    insert_at = op_idx + 1
    new_op = Op.r(key)
    new_sk.transactions[snapshot_tid].ops.insert(insert_at, new_op)

    # Now any op at the same tid with op_idx > op_idx in the original
    # observation's reads/predicate_reads must shift by +1.
    new_reads: dict[tuple[int, int], object] = {}
    for (t, j), v in obs.reads.items():
        if t == snapshot_tid and j > op_idx:
            new_reads[(t, j + 1)] = v
        else:
            new_reads[(t, j)] = v
    new_reads[(snapshot_tid, insert_at)] = candidate

    new_pred_reads: dict[tuple[int, int], list[tuple[int, int]]] = {}
    for (t, j), rows in obs.predicate_reads.items():
        if t == snapshot_tid and j > op_idx:
            new_pred_reads[(t, j + 1)] = list(rows)
        else:
            new_pred_reads[(t, j)] = list(rows)

    new_obs = Observation(
        skeleton=new_sk,
        reads=new_reads,
        predicate_reads=new_pred_reads,
        aborted=dict(obs.aborted),
        final_state=dict(obs.final_state),
        start_ns=dict(obs.start_ns),
        commit_ns=dict(obs.commit_ns),
        sut=obs.sut,
        error=obs.error,
    )
    return new_obs


def _candidate_is_consistent(
    obs: Observation,
    snapshot_tid: int,
    op_idx: int,
    key: int,
    candidate,
    timeout_ms: int,
) -> tuple[bool, dict[str, bool]]:
    """Run the encoder with the candidate pinned. Return
    (any_level_accepts, per_model)."""
    modified = _modify_observation_with_ghost_pin(
        obs, snapshot_tid, op_idx, key, candidate
    )
    verdict = classify(modified, timeout_ms=timeout_ms)
    any_pass = any(verdict.per_model.values())
    return any_pass, verdict.per_model


def _try_count_family_size(obs: Observation) -> tuple[Optional[int], list[str]]:
    """Best-effort SER count via counting.count_ser_orders.

    Imported lazily to avoid a hard dep when the user only wants
    forced/free decomposition. Returns (size_or_None, notes)."""
    notes: list[str] = []
    try:
        from .counting import count_ser_orders
    except Exception as e:  # pragma: no cover
        notes.append(f"counting module unavailable: {e!r}")
        return None, notes
    sk = obs.skeleton
    n_committed = sum(
        1 for tid in range(sk.n_txns) if not obs.aborted.get(tid, False)
    )
    if n_committed > 6:
        notes.append(
            f"family_size: skipped — {n_committed} committed txns exceeds "
            "the n=6 cheap-counting threshold"
        )
        return None, notes
    try:
        result = count_ser_orders(obs, max_models=2000, time_budget_s=5.0)
    except Exception as e:
        notes.append(f"family_size: counting failed: {e!r}")
        return None, notes
    if result.cap_reached:
        notes.append(
            f"family_size: cap reached after {result.count} models; "
            "treating as intractable"
        )
        return None, notes
    return result.count, notes


# ---------- Public API ----------


def extract_ghost_family(
    obs: Observation,
    value_space: Optional[set] = None,
    enumeration_budget: int = 50,
    timeout_ms: int = 5000,
    compute_family_size: bool = True,
) -> GhostFamily:
    """Extract the GhostFamily implied by the observation.

    Parameters
    ----------
    obs: the input observation. Must contain at least one predicate-read
        for ghost-positions to be non-empty.
    value_space: bounded set of candidate values. If None, auto-derive
        from the observation's writes/reads/predicates; ABSENT is always
        included.
    enumeration_budget: cap on the total number of (ghost, candidate)
        pairs to test. Excess candidates are silently truncated and a
        note is recorded.
    timeout_ms: per-classify timeout passed through to inference.
    compute_family_size: whether to run counting.count_ser_orders.
        Skipped automatically for histories with >6 committed txns.

    Returns
    -------
    GhostFamily with forced_versions, free_versions, consistent_with,
    and (optionally) family_size populated.
    """
    notes: list[str] = []

    # First pass: per-isolation-level acceptance for the unmodified obs.
    base_verdict = classify(obs, timeout_ms=timeout_ms)
    consistent_with = dict(base_verdict.per_model)

    # Identify ghost positions.
    ghosts = _ghost_positions(obs)
    if not ghosts:
        notes.append(
            "no ghost positions: observation has no predicate reads with "
            "absent matchable rows"
        )
        family_size, csz_notes = (
            _try_count_family_size(obs) if compute_family_size else (None, [])
        )
        notes.extend(csz_notes)
        return GhostFamily(
            forced_versions={},
            free_versions={},
            consistent_with=consistent_with,
            family_size=family_size,
            notes=notes,
        )

    # Build value-space.
    if value_space is None:
        vspace = _auto_value_space(obs)
        notes.append(
            f"auto-derived value_space (size {len(vspace)}): "
            f"{sorted([repr(v) if v is not ABSENT else 'ABSENT' for v in vspace])}"
        )
    else:
        vspace = set(value_space)
        vspace.add(ABSENT)
        notes.append(f"caller-supplied value_space (size {len(vspace)})")

    forced_versions: dict[tuple[int, int], object] = {}
    free_versions: dict[tuple[int, int], set] = {}

    # Enumerate (ghost, candidate) pairs.
    budget_used = 0
    truncated = False
    for snap_tid, op_idx, key, predicate, _observed_keys in ghosts:
        if truncated:
            break

        # Filter candidates plausible for this ghost.
        plausible = [
            c for c in vspace if _candidate_filter(predicate, key, c)
        ]
        # Stable iteration order: ABSENT first, then numeric ascending.
        plausible.sort(
            key=lambda x: (
                0 if x is ABSENT else 1,
                0 if x is ABSENT else x,
            )
        )

        consistent_candidates: set = set()
        for cand in plausible:
            if budget_used >= enumeration_budget:
                truncated = True
                notes.append(
                    f"enumeration budget {enumeration_budget} reached; "
                    "remaining candidates skipped (free_versions may "
                    "under-count freedom)"
                )
                break
            budget_used += 1
            ok, _per_model = _candidate_is_consistent(
                obs, snap_tid, op_idx, key, cand, timeout_ms=timeout_ms
            )
            if ok:
                consistent_candidates.add(cand)

        if len(consistent_candidates) == 1:
            (uniq,) = consistent_candidates
            forced_versions[(snap_tid, key)] = uniq
        elif len(consistent_candidates) > 1:
            free_versions[(snap_tid, key)] = consistent_candidates
        else:
            # 0 candidates consistent: record as a note. This means the
            # observation's predicate-read constrains this ghost so
            # tightly that within the bounded value-space no candidate
            # works. This is suspicious — either the observation is
            # actually inconsistent, or the value-space is too narrow.
            notes.append(
                f"ghost (T{snap_tid}, k={key}): 0 consistent candidates "
                f"in bounded value-space — observation may be "
                f"inconsistent at this position, or value_space is "
                f"too narrow"
            )

    family_size: Optional[int] = None
    if compute_family_size:
        family_size, csz_notes = _try_count_family_size(obs)
        notes.extend(csz_notes)

    return GhostFamily(
        forced_versions=forced_versions,
        free_versions=free_versions,
        consistent_with=consistent_with,
        family_size=family_size,
        notes=notes,
    )
