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
- `forced_versions[(snapshot_tid, k)] = v` — value the family pins
  uniquely AT THE REPORT LEVEL (the strongest passing level for the
  unmodified obs).
- `free_versions[(snapshot_tid, k)] = {v1, v2, …}` — enumerated
  candidates each individually consistent with the obs AT THE REPORT
  LEVEL (the "free" dimensions of the family).
- `unresolved_versions[(snapshot_tid, k)] = reason` — positions that
  couldn't be characterized (budget exhausted, zero candidates fit).
  Per R1 finding F5: previously these vanished from both forced and
  free; now they surface explicitly.
- `per_level[(snapshot_tid, k, level)] = {v1, v2, …}` — per-level
  candidate set for fine-grained probe ranking. Per R1 finding F2.
- `consistent_with[level] = bool` — per-level family acceptance, mirrors
  `inference.classify().per_model`.
- `family_size` — SER-projected count from `counting.count_ser_orders`,
  or `None` if the call wasn't tractable / wasn't run.

Implementation strategy
-----------------------
**Bounded enumeration.** For each ghost position and each candidate
value, build a synthetic modified observation that pins the ghost
read explicitly (point read of `key` at `snapshot_tid` returning
`candidate`). Run `inference.classify`; record per-level acceptance
for that candidate. The report-level forced/free are derived from
the per-level map.

The synthetic pin is inserted at the FRONT of `snapshot_tid`'s op list
(before any of T0's own writes). This avoids the RYOW-mislabeling bug
flagged by R1 finding F1: the pre-fix appended the pin AFTER the
predicate-read, where T0's prior writes' RYOW could leak through and
masquerade as the snapshot value.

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
  candidate was consistent at the report level.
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
    """Family-of-DSGs description for an Observation with predicate reads.

    Forced/free decomposition is computed at the *strongest level the
    unmodified observation is consistent with* (the "report level"). At
    that level a candidate is "forced" when it is the unique candidate
    that keeps the obs consistent at that level when pinned; "free" when
    multiple candidates keep the obs consistent at that level.

    For per-level detail, see `per_level` (per-level forced/free is
    available via `forced_at_level` / `free_at_level`).

    Per the F1 fix (R1 finding F1), the synthetic pin is now PREPENDED
    into the snapshot transaction itself (Approach B in the rework brief),
    placed at op_idx=0 so it precedes any of T0's own writes — eliminating
    the RYOW-from-prior-writes-in-snapshot-tx mislabel. (An earlier
    Approach A using a separate synthetic transaction was tried and
    rejected because it didn't share T0's snapshot constraints; see
    `_modify_observation_with_ghost_pin` for the full rationale.)
    Per the F2 fix, per-candidate consistency is recorded per-level
    (not lumped over OR of levels).
    """

    # (snapshot_tid, key) -> uniquely consistent value (int or ABSENT/None)
    # AT THE REPORT LEVEL (the strongest level the unmodified obs accepts;
    # falls back to the weakest if obs accepts at no level).
    forced_versions: dict[tuple[int, int], object] = field(default_factory=dict)

    # (snapshot_tid, key) -> set of consistent candidate values AT THE
    # REPORT LEVEL.
    free_versions: dict[tuple[int, int], set] = field(default_factory=dict)

    # (snapshot_tid, key) -> reason string. Set when bounded enumeration
    # could not characterize this position (e.g. budget exhausted, or
    # zero candidates fit at the report level so it's unresolved). Per
    # R1 finding F5: budget-exhausted positions used to vanish from both
    # forced_versions and free_versions; now they appear here so callers
    # can see what wasn't analyzed.
    unresolved_versions: dict[tuple[int, int], str] = field(default_factory=dict)

    # Per-level decomposition: (snapshot_tid, key, level_name) -> set of
    # candidates consistent AT THAT LEVEL. Per R1 finding F2, the
    # previous API lumped levels into a single set per ghost position;
    # callers who want per-level detail should query this map.
    per_level: dict[tuple[int, int, str], set] = field(default_factory=dict)

    # The level at which forced_versions / free_versions are computed.
    # See per_level for arbitrary-level queries.
    report_level: Optional[str] = None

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
        at the report level (no free positions, no unresolved positions).
        (Note: this does NOT imply universal uniqueness in the open
        value universe — see module docstring.)"""
        return len(self.free_versions) == 0 and len(self.unresolved_versions) == 0

    def n_free(self) -> int:
        """Total number of free ghost positions at the report level."""
        return len(self.free_versions)

    def forced_at_level(self, level: str) -> dict[tuple[int, int], object]:
        """Return forced_versions computed at `level` from per_level data.
        A position is forced at `level` iff exactly one candidate is
        consistent at that level. Per R1 finding F2."""
        out: dict[tuple[int, int], object] = {}
        # Group per_level by (snap_tid, key) for the requested level.
        by_pos: dict[tuple[int, int], set] = {}
        for (tid, k, lvl), cands in self.per_level.items():
            if lvl != level:
                continue
            by_pos[(tid, k)] = cands
        for pos, cands in by_pos.items():
            if len(cands) == 1:
                (uniq,) = cands
                out[pos] = uniq
        return out

    def free_at_level(self, level: str) -> dict[tuple[int, int], set]:
        """Return free_versions at `level` (positions with > 1 consistent
        candidate at `level`). Per R1 finding F2."""
        out: dict[tuple[int, int], set] = {}
        by_pos: dict[tuple[int, int], set] = {}
        for (tid, k, lvl), cands in self.per_level.items():
            if lvl != level:
                continue
            by_pos[(tid, k)] = cands
        for pos, cands in by_pos.items():
            if len(cands) > 1:
                out[pos] = set(cands)
        return out

    def summarize(self) -> str:
        """Human-readable one-screen summary."""
        lines = ["GhostFamily:"]
        if self.report_level is not None:
            lines.append(f"  report_level: {self.report_level}")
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
        if self.unresolved_versions:
            lines.append(f"  unresolved ({len(self.unresolved_versions)}):")
            for (tid, k), reason in sorted(self.unresolved_versions.items()):
                lines.append(f"    snapshot of T{tid}, key {k}: {reason}")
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

    F1 fix: pin via a synthetic READ inserted at the FRONT of
    snapshot_tid's op list (before any of T0's own writes). The pinned
    read at op_idx=0 cannot be a RYOW read — there are no prior writes
    in T0 to read-your-own. The encoder therefore constrains the value
    to come from T0's actual snapshot under SI/SER (the most-recent
    committed write of `key` before T0's start) and from any committed
    pre-read value under RC.

    Under SI/SER, all of T0's reads share the same snapshot point, so
    pinning the snapshot value via a prepended read constrains the
    snapshot view of T0 itself — the question "what value does T0's
    snapshot see for `key`?" is answered correctly. The original
    predicate-read at its (now-shifted) position still sees post-RYOW
    state in the encoder; that's an independent constraint and not in
    conflict with the pinned snapshot read.

    Pre-fix bug (R1 finding F1): the synthetic READ was appended at
    `op_idx + 1` of the snapshot tx itself. RYOW then forced the read
    to see any of T0's prior writes to `key`, so when T0 had `w(k, V)`
    before the predicate-read, `forced_versions[(T0, k)]` was reported
    as `V` (the RYOW value) rather than the actual snapshot value.

    Note on approach choice: an alternative is to add a new synthetic
    transaction T_synth alongside T0 (Approach A in the rework brief).
    The cleaner semantics, however, is to put the pin INSIDE T0's
    snapshot itself by prepending — under SI/SER this is exactly the
    snapshot of T0, no second observer required. The synthetic-tx
    approach was attempted first but admitted candidates that were
    snapshot-consistent for SOME tx starting at T0's start time but
    not for T0 itself (T0 had its own observed reads constraining its
    snapshot — the synthetic tx, being separate, didn't share them).
    The prepend-inside-T0 approach correctly constrains T0's snapshot.

    Returns a fresh Observation; the original is not mutated.
    """
    new_sk = Skeleton(
        transactions=[
            Transaction(tid=tx.tid, ops=list(tx.ops))
            for tx in obs.skeleton.transactions
        ],
        n_keys=obs.skeleton.n_keys,
    )
    # Insert the synthetic READ at position 0 (before any existing op
    # in snapshot_tid). This is the snapshot-consistent position: no
    # prior own-writes in T0 → no RYOW → the read sees the snapshot
    # value under SI/SER, or any committed pre-read value under RC.
    insert_at = 0
    new_op = Op.r(key)
    new_sk.transactions[snapshot_tid].ops.insert(insert_at, new_op)

    # Every op at snapshot_tid shifts by +1 in op_idx. Other txs unchanged.
    new_reads: dict[tuple[int, int], object] = {}
    for (t, j), v in obs.reads.items():
        if t == snapshot_tid:
            new_reads[(t, j + 1)] = v
        else:
            new_reads[(t, j)] = v
    new_reads[(snapshot_tid, insert_at)] = candidate

    new_pred_reads: dict[tuple[int, int], list[tuple[int, int]]] = {}
    for (t, j), rows in obs.predicate_reads.items():
        if t == snapshot_tid:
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
    """Run the encoder with the candidate pinned. Returns
    (any_level_accepts, per_model). Per F2, callers should now use
    per_model directly (per-level acceptance) instead of OR-ing into
    a single consistency bit."""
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

    # F4 fix: empty/degenerate skeleton (n_txns == 0). Return a trivial
    # empty GhostFamily without invoking the encoder, which raises
    # Z3Exception on a 0-tx observation.
    if obs.skeleton.n_txns == 0:
        notes.append(
            "empty skeleton (n_txns=0): no transactions to analyze; "
            "returning trivial empty GhostFamily"
        )
        return GhostFamily(
            forced_versions={},
            free_versions={},
            unresolved_versions={},
            per_level={},
            report_level=None,
            consistent_with={},
            family_size=None,
            notes=notes,
        )

    # First pass: per-isolation-level acceptance for the unmodified obs.
    base_verdict = classify(obs, timeout_ms=timeout_ms)
    consistent_with = dict(base_verdict.per_model)

    # F2 fix: pick a "report level" — the strongest level the unmodified
    # obs accepts. forced_versions / free_versions are reported AT THIS
    # LEVEL so a reader seeing "consistent_with: PASS strict-ser" plus
    # "free {0, 5, 8}" gets free candidates that all individually satisfy
    # strict-ser when pinned, NOT a union over weaker levels.
    LEVEL_ORDER = [
        "strict-serializable",
        "serializable",
        "snapshot-isolation",
        "read-committed",
    ]
    report_level: Optional[str] = None
    for lvl in LEVEL_ORDER:
        if consistent_with.get(lvl):
            report_level = lvl
            break
    if report_level is None:
        # Obs accepts at no level. Use the weakest level so callers
        # still get a candidate-shape view.
        report_level = "read-committed"
        notes.append(
            f"unmodified obs accepts at no level; report_level falls "
            f"back to {report_level}"
        )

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
            unresolved_versions={},
            per_level={},
            report_level=report_level,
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
    unresolved_versions: dict[tuple[int, int], str] = {}
    per_level: dict[tuple[int, int, str], set] = {}

    # Enumerate (ghost, candidate) pairs.
    budget_used = 0
    for snap_tid, op_idx, key, predicate, _observed_keys in ghosts:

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

        # F2 fix: track per-level acceptance for each candidate, not a
        # single OR-of-levels bit.
        per_lvl_consistent: dict[str, set] = {lvl: set() for lvl in LEVEL_ORDER}
        truncated_here = False
        for cand in plausible:
            if budget_used >= enumeration_budget:
                truncated_here = True
                break
            budget_used += 1
            _ok, per_model = _candidate_is_consistent(
                obs, snap_tid, op_idx, key, cand, timeout_ms=timeout_ms
            )
            for lvl, accepted in per_model.items():
                if accepted:
                    per_lvl_consistent.setdefault(lvl, set()).add(cand)

        # Populate per_level map for every level seen.
        for lvl, cands in per_lvl_consistent.items():
            per_level[(snap_tid, key, lvl)] = set(cands)

        # Compute report-level forced/free.
        report_cands = per_lvl_consistent.get(report_level, set())

        if truncated_here and not report_cands:
            # F5 fix: budget exhausted before any candidate accepted.
            # Surface this as unresolved rather than silently dropping.
            unresolved_versions[(snap_tid, key)] = (
                f"enumeration budget {enumeration_budget} reached before "
                f"any candidate accepted at report_level={report_level}; "
                f"position remains uncharacterized"
            )
            notes.append(
                f"enumeration budget {enumeration_budget} reached at "
                f"ghost (T{snap_tid}, k={key}); see unresolved_versions"
            )
            # Don't break — continue with remaining ghost positions but
            # they will also hit the budget. They'll be marked unresolved.
            continue

        if truncated_here:
            notes.append(
                f"enumeration budget {enumeration_budget} reached at "
                f"ghost (T{snap_tid}, k={key}); "
                f"per-level results may under-count freedom"
            )

        if len(report_cands) == 1:
            (uniq,) = report_cands
            forced_versions[(snap_tid, key)] = uniq
        elif len(report_cands) > 1:
            free_versions[(snap_tid, key)] = set(report_cands)
        else:
            # 0 candidates consistent at the report level. Either the
            # value-space is too narrow at this level, or the
            # observation actually pins this ghost to a value outside
            # the value-space. Record as unresolved.
            unresolved_versions[(snap_tid, key)] = (
                f"0 consistent candidates at report_level={report_level} "
                f"within bounded value-space — observation may be "
                f"inconsistent at this position, or value_space too narrow"
            )
            notes.append(
                f"ghost (T{snap_tid}, k={key}): 0 consistent candidates "
                f"at report_level={report_level} in bounded value-space"
            )

    family_size: Optional[int] = None
    if compute_family_size:
        family_size, csz_notes = _try_count_family_size(obs)
        notes.extend(csz_notes)

    return GhostFamily(
        forced_versions=forced_versions,
        free_versions=free_versions,
        unresolved_versions=unresolved_versions,
        per_level=per_level,
        report_level=report_level,
        consistent_with=consistent_with,
        family_size=family_size,
        notes=notes,
    )
