"""E13: Set-theoretic / SMT-based Adya inference oracle.

Given an Observation (skeleton + per-(tid, op_idx) observed reads +
per-tx commit/abort), check which consistency models the history is
consistent with. Returns the strongest passing model.

Encoding strategy: per-tx commit_pos integer variables, distinct. For
each observed read of (k, v) by a committed tx i, the constraint that
v is either the initial 0 (no committed writer of k before i in the
order) OR the most-recent committed write of k by some tx j with
commit_pos[j] < commit_pos[i].

Different consistency models add different constraints on top of this
read-from skeleton:
  - RC: per-read existence check, no global ordering constraint.
  - SI: per-tx snapshot point; all reads from the same snapshot;
        WW-conflict prevention between concurrent committed txs.
  - SER: total order on committed txs respected by every read.
  - Strict SER: deferred (requires real-time observability).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import z3

from .harness import Observation
from .model import OpKind, Skeleton, predicate_matches


@dataclass
class InferenceVerdict:
    """E13's analog of ElleVerdict."""
    strongest_consistency: Optional[str]
    per_model: dict[str, bool]
    notes: list[str] = field(default_factory=list)


# ---------- Helpers shared across model checks ----------

# Use a distinct singleton string sentinel that cannot collide with any
# int value a user might legitimately WRITE. Pre-fix, DELETE_SENTINEL
# was the int -1, which collided with `Op.w(k, -1)` — a user WRITE of
# -1 was confused for a DELETE, causing both false-positive rejections
# (legitimate read of -1 → "DELETE_SENTINEL leak") and false-negative
# acceptances (NULL read after w(k, -1) → falsely accepted as DELETE).
# Per RED_TEAM_E13_ROUND6 finding 1.
DELETE_SENTINEL = "__DELETED__"  # value used internally to mark a deleted row


def _op_writes_key(op, k: int, v=None) -> bool:
    """True if op is a writing op to key k (with value v, if specified).
    Treats INSERT as equivalent to WRITE; treats DELETE as writing a
    sentinel DELETE_SENTINEL value."""
    if op.kind in (OpKind.WRITE, OpKind.INSERT) and op.key == k:
        return v is None or op.value == v
    if op.kind == OpKind.DELETE and op.key == k:
        return v is None or v == DELETE_SENTINEL
    return False


def _op_write_value(op, k: int):
    """Return the effective written value for op on key k, or None if
    op doesn't write k."""
    if op.kind in (OpKind.WRITE, OpKind.INSERT) and op.key == k:
        return op.value
    if op.kind == OpKind.DELETE and op.key == k:
        return DELETE_SENTINEL
    return None


def _tx_effective_state(sk: Skeleton, tid: int, key: int):
    """Compute tx `tid`'s effective committed state for `key` under PG
    row-state semantics IN ISOLATION:
      - WRITE = UPDATE: no-op on absent row; sets value on present row.
      - INSERT: makes row present at inserted value.
      - DELETE: makes row absent (returns DELETE_SENTINEL).
    Returns the value the row holds after all ops, or None if the tx
    didn't touch `key` (or all touches were no-ops in isolation). Per
    RED_TEAM_E13_ROUND6 finding 2 (cross-tx parallel of round-5's
    _own_preceding_write fix).

    Important: this is computed in isolation (the tx's view of the row
    at its start). A pure WRITE on an *insertable* key returns None
    here, because in isolation the row is absent and the WRITE no-ops.
    But under cross-tx serial composition, if some INSERT-effective tx
    commits before this tx, the WRITE IS effective. Use
    `_tx_conditional_write_value` to detect such cross-tx-conditional
    writers; the public helpers `_writers_of_key` and
    `_writers_of_key_value` already include them. Per
    RED_TEAM_H16_COUNTING_R3.md "bug B" / HYPOTHESES.md H18.
    """
    initial_present = _is_initially_populated(sk, key)
    present = initial_present
    last_change = None
    for op in sk.transactions[tid].ops:
        if op.kind == OpKind.WRITE and op.key == key:
            if present:
                last_change = op.value
        elif op.kind == OpKind.INSERT and op.key == key:
            present = True
            last_change = op.value
        elif op.kind == OpKind.DELETE and op.key == key:
            present = False
            last_change = DELETE_SENTINEL
    return last_change


def _tx_conditional_write_value(sk: Skeleton, tid: int, key: int):
    """Return the value of `tid`'s pure-WRITE on `key` whose effect is
    cross-tx-conditional (only takes effect under serial orders where
    some INSERT-effective writer precedes `tid`), or None if `tid` is
    not such a writer.

    A "pure-WRITE-on-insertable" writer is a tx that:
      - has at least one WRITE of `key`,
      - has no INSERT/DELETE of `key`,
      - and `key` is *insertable* (i.e., not initially populated).

    Such a tx's `_tx_effective_state` returns None (the WRITE no-ops in
    isolation against the absent row), so `_writers_of_key` would
    incorrectly drop it. The encoders need to know about it AND about
    the precondition for its WRITE to take effect: `pos[some_inserter]
    < pos[tid]` (or `commit[some_inserter] < commit[tid]` for SI).

    Per RED_TEAM_H16_COUNTING_R3.md "bug B" / HYPOTHESES.md H18.
    """
    if _is_initially_populated(sk, key):
        return None  # row always present; WRITE not conditional
    last_write = None
    for op in sk.transactions[tid].ops:
        if op.kind == OpKind.INSERT and op.key == key:
            return None  # has own INSERT; effective state already non-None
        if op.kind == OpKind.DELETE and op.key == key:
            return None  # has own DELETE; intra-tx absence is real
        if op.kind == OpKind.WRITE and op.key == key:
            last_write = op.value
    return last_write


def _insert_effective_set(sk: Skeleton, obs: Observation, key: int,
                          exclude_tid: int) -> set[int]:
    """Set of committed tx ids whose effective contribution to `key`
    brings the row to a *present* state via INSERT. Mirrors the helper
    of the same name in `counting.py`.

    A pure WRITE on an insertable key is NOT insert-effective: the
    WRITE doesn't bring an absent row back. Used by encoders to gate
    the precondition for cross-tx-conditional pure-WRITE writers.

    Per RED_TEAM_H16_COUNTING_R2.md Mutation E + RED_TEAM_H16_COUNTING_R3
    "bug B" / HYPOTHESES.md H18.
    """
    out: set[int] = set()
    for tid in range(sk.n_txns):
        if tid == exclude_tid or obs.aborted.get(tid, False):
            continue
        if not any(op.kind == OpKind.INSERT and op.key == key
                   for op in sk.transactions[tid].ops):
            continue
        eff = _tx_effective_state(sk, tid, key)
        if eff is not None and eff != DELETE_SENTINEL:
            out.add(tid)
    return out


def _writers_of_key_value(sk: Skeleton, obs: Observation, k: int, v: int):
    """Yield committed tx ids whose effective committed state for `k`
    is `v` under PG row-state semantics, including pure-WRITE writers
    on insertable keys whose contribution is cross-tx-conditional.

    Per RED_TEAM_E13_ROUND6 finding 2: WRITE-on-absent-row is a no-op
    cross-tx as well as intra-tx for txs that DELETE the row first
    intra-tx (a tx with [w(k, x), delete(k), w(k, y)] effectively
    DELETEs k, not writes y).

    Per RED_TEAM_H16_COUNTING_R3 / H18: a pure-WRITE-only tx on an
    insertable key is also yielded (its effective state in isolation is
    None but cross-tx an INSERT-effective writer can make its WRITE
    take effect). The encoder is responsible for adding the
    `pos[some_inserter] < pos[this_writer]` precondition when it uses
    such a writer as a read source.
    """
    for tid in range(sk.n_txns):
        if obs.aborted.get(tid, False):
            continue
        effective = _tx_effective_state(sk, tid, k)
        if effective is not None and effective == v:
            yield tid
            continue
        # H18 fix: pure-WRITE-on-insertable writer.
        cond_v = _tx_conditional_write_value(sk, tid, k)
        if cond_v is not None and cond_v == v:
            yield tid


def _own_preceding_write(sk: Skeleton, tid: int, op_idx: int, key: int):
    """Return the latest *effective* preceding own-write of `key` by tx
    `tid` (in program order, ops with index < op_idx), or None if no own
    op affected the row's state.

    Models PG-style row-state semantics:
      - WRITE = UPDATE: applies only when the row is present; no-op when
        the row is absent (does NOT bring it back).
      - INSERT: makes the row present at the inserted value.
      - DELETE: makes the row absent (returns DELETE_SENTINEL).

    This matters for `delete(k), w(k, v')` chains: the WRITE is a no-op
    on the absent row, so a subsequent r(k)=NULL is correct, not a RYOW
    violation. Per RED_TEAM_E13_ROUND5 finding 1.
    """
    initial_present = _is_initially_populated(sk, key)
    present = initial_present
    last_change = None  # None = no own op has changed state yet
    for j, op in enumerate(sk.transactions[tid].ops):
        if j >= op_idx:
            break
        if op.kind == OpKind.WRITE and op.key == key:
            if present:
                last_change = op.value
            # else: UPDATE on absent row is a no-op
        elif op.kind == OpKind.INSERT and op.key == key:
            present = True
            last_change = op.value
        elif op.kind == OpKind.DELETE and op.key == key:
            present = False
            last_change = DELETE_SENTINEL
    return last_change


def _own_preceding_is_pure_write(sk: Skeleton, tid: int, op_idx: int, key: int) -> bool:
    """True iff the reader's own preceding ops on `key` (op idx < op_idx)
    consist only of WRITEs — no INSERT or DELETE. When this is true and
    `_own_preceding_write` returned a non-None value, that value comes
    purely from a WRITE on a present row (initially-populated key), and
    the WRITE's cross-tx effectiveness is conditional on no cross-tx
    DELETE-effective writer clearing the row before the reader's
    snapshot. Per RED_TEAM_H18_FIX.md finding 3 (extended)."""
    has_write = False
    for j, op in enumerate(sk.transactions[tid].ops):
        if j >= op_idx:
            break
        if op.key != key:
            continue
        if op.kind in (OpKind.INSERT, OpKind.DELETE):
            return False
        if op.kind == OpKind.WRITE:
            has_write = True
    return has_write


def _own_preceding_write_conditional(sk: Skeleton, tid: int, op_idx: int, key: int):
    """Return the value of `tid`'s latest preceding own pure-WRITE of
    `key` (in program order, ops with index < op_idx) whose effect is
    cross-tx-conditional, or None if no such pure-WRITE exists.

    Symmetric reader-side analog of `_tx_conditional_write_value`. Per
    RED_TEAM_H18_FIX.md finding 3 (reader-side RYOW gap).

    Use when `_own_preceding_write` returns None on an insertable key:
    if this helper returns a non-None value W, then under any cross-tx
    serial composition where some INSERT-effective writer commits before
    the reader, the reader's own WRITE of W is also effective and RYOW
    requires the read to see W (or a later own change). Returns None if:
      - the key is initially populated (in-isolation semantics suffice),
      - or the reader has an own INSERT/DELETE of `key` before `op_idx`
        (in-isolation `_own_preceding_write` already gives the right
        answer), or
      - the reader has no preceding pure-WRITE of `key` at all.
    """
    if _is_initially_populated(sk, key):
        return None
    last_write = None
    for j, op in enumerate(sk.transactions[tid].ops):
        if j >= op_idx:
            break
        if op.kind == OpKind.INSERT and op.key == key:
            return None
        if op.kind == OpKind.DELETE and op.key == key:
            return None
        if op.kind == OpKind.WRITE and op.key == key:
            last_write = op.value
    return last_write


def _validate_no_sentinel_leak(obs: Observation) -> tuple[bool, str]:
    """Reject observations where DELETE_SENTINEL appears as an observed
    value. A real SUT cannot produce DELETE_SENTINEL: deleted rows
    return NULL on a point read and do not appear in any predicate's
    result set. Permitting such observations would let a malformed
    harness or adversarial input mask delete-driven inconsistencies as
    consistent verdicts (per RED_TEAM_INSERT_DELETE recommendation 4).
    """
    for (tid, op_idx), v in obs.reads.items():
        if v == DELETE_SENTINEL:
            return False, (
                f"observation invalid: read({tid},{op_idx}) returned "
                f"DELETE_SENTINEL ({DELETE_SENTINEL}); deleted rows "
                f"return NULL, not the sentinel")
    for (tid, op_idx), rows in obs.predicate_reads.items():
        for (k, v) in rows:
            if v == DELETE_SENTINEL:
                return False, (
                    f"observation invalid: predicate_read({tid},{op_idx}) "
                    f"contains row ({k},{DELETE_SENTINEL}); deleted rows "
                    f"do not appear in any predicate result set")
    return True, ""


def _writers_of_key(sk: Skeleton, obs: Observation, key: int, exclude_tid: int):
    """Yield (tid, effective_value) for every committed tx whose
    effective committed state for `key` is non-trivial (it touched key
    in a way that produced an observable end-state), excluding
    `exclude_tid`. Effective state is computed under PG row-state
    semantics — WRITE-on-absent is a no-op. Per RED_TEAM_E13_ROUND6
    finding 2 (cross-tx parallel of round-5's _own_preceding_write).

    Per RED_TEAM_H16_COUNTING_R3 / HYPOTHESES.md H18: also yields
    pure-WRITE-on-insertable writers, whose effective state in isolation
    is None but which contribute their WRITE value cross-tx when an
    INSERT-effective writer commits before them. Encoders must add the
    precondition `pos[some_inserter] < pos[this_writer]` when using
    such a writer as a source-of-read; the helper
    `_insert_effective_set` identifies INSERT-effective writers, and a
    pure-WRITE-on-insertable writer is precisely one that's in the
    yielded set but NOT in the `_insert_effective_set` (and the key is
    not initially populated).
    """
    for tid in range(sk.n_txns):
        if tid == exclude_tid or obs.aborted.get(tid, False):
            continue
        effective = _tx_effective_state(sk, tid, key)
        if effective is not None:
            yield (tid, effective)
            continue
        # H18 fix: pure-WRITE-on-insertable writer.
        cond_v = _tx_conditional_write_value(sk, tid, key)
        if cond_v is not None:
            yield (tid, cond_v)


def _inserters_of_key(sk: Skeleton, obs: Observation, key: int, exclude_tid: int):
    """Yield committed tx ids that INSERT `key`."""
    for tid, txn in enumerate(sk.transactions):
        if tid == exclude_tid or obs.aborted.get(tid, False):
            continue
        for op in txn.ops:
            if op.kind == OpKind.INSERT and op.key == key:
                yield tid
                break


def _is_genuine_cross_tx_deleter(sk: Skeleton, tid: int, key: int) -> bool:
    """True if `tid` is a *genuine* cross-tx deleter of `key`: its DELETE
    actually removes a row that some OTHER tx inserted, not just its own
    intra-tx INSERT.

    A tx that has BOTH an INSERT and a DELETE of `key` (in any order
    yielding effective DELETE_SENTINEL — i.e., INSERT then DELETE) is
    NOT a genuine cross-tx deleter: the DELETE consumed only its own
    INSERT, leaving cross-tx state untouched. PG semantically: such a
    tx is a no-op cross-tx for that key.

    Pre-rework, `_insert_delete_pairs` paired such tx-as-deleter with
    other inserters, generating false-positive cycles on Probes 4b/7/9
    (RED_TEAM_H17_FIX_R2.md).
    """
    for op in sk.transactions[tid].ops:
        if op.kind == OpKind.INSERT and op.key == key:
            return False
    return True


def _is_genuine_cross_tx_inserter(sk: Skeleton, tid: int, key: int) -> bool:
    """True if `tid` is a *genuine* cross-tx inserter of `key`: it has an
    INSERT op of `key` AND its effective committed state is a non-sentinel
    value (the INSERT survived intra-tx).

    A tx with [INSERT(k,v), DELETE(k)] is NOT a genuine cross-tx
    inserter: its INSERT was shadowed intra-tx, leaving DELETE_SENTINEL
    as effective state — cross-tx invisible.
    """
    if _tx_effective_state(sk, tid, key) == DELETE_SENTINEL:
        return False
    for op in sk.transactions[tid].ops:
        if op.kind == OpKind.INSERT and op.key == key:
            return True
    return False


def _ins_before_del_evidence(obs: Observation, ins_tid: int, del_tid: int) -> bool:
    """True iff the system has positive evidence that `ins_tid` precedes
    `del_tid` (in the row-instance lifecycle sense): either real-time
    `commit_ns[ins_tid] < start_ns[del_tid]`, or — when real-time is
    unavailable — tx-index `ins_tid < del_tid` (process-order fallback).

    The H17 constraint is fired only when this evidence holds. Without
    evidence, we treat the deleter as potentially deleting a not-yet-
    inserted row (a no-op DELETE), per cp's positional model.

    This is the per-row-instance analog of the over-strict Cartesian-
    product H17 fix that was overturned in `RED_TEAM_H17_FIX_R2.md`.
    """
    ci = obs.commit_ns.get(ins_tid) if obs.commit_ns else None
    sj = obs.start_ns.get(del_tid) if obs.start_ns else None
    if ci is not None and sj is not None:
        return ci < sj
    # Fallback: tx-index process order.
    return ins_tid < del_tid


def _has_downstream_observation(sk: Skeleton, obs: Observation,
                                ins_tid: int, del_tid: int, key: int) -> bool:
    """True iff the row instance `(ins_tid, del_tid, key)` has a
    downstream observable read by some other tx.

    Two flavors of "observable read" qualify:
    1. Some committed tx other than the inserter point-reads `key` and
       gets a non-NULL value (i.e., observed the inserter's row).
    2. Some predicate-read result-set contains a `(key, *)` row.

    NULL reads alone do NOT qualify — a NULL read is consistent with
    "row never existed" so cp's positional model does not force an
    ordering between inserter and deleter on that evidence.

    cp's positional SER model emits a wr/rw edge on the inserter→deleter
    pair only when SOME tx observes the row instance's value. Without
    such an observation, the inserter and deleter are unconstrained
    relative to each other in cp's SER analysis (the deleter can be
    placed before the inserter as a no-op, the inserter then creates
    a fresh row instance that nobody reads).

    Used by `_insert_delete_pairs(level="ser")` to gate the H17 pair
    at SI / SER levels. At strict-SER, real-time evidence alone is
    sufficient (no observation gate — strict-SER respects real-time).
    Per RED_TEAM_H17_FIX_R3 R4 narrowing.
    """
    for tid, txn in enumerate(sk.transactions):
        if tid == ins_tid:
            continue
        if obs.aborted.get(tid, False):
            continue
        for op_idx, op in enumerate(txn.ops):
            if op.kind == OpKind.READ and op.key == key:
                v = obs.reads.get((tid, op_idx))
                if v is not None:
                    # Reader observed a non-absent value for `key`:
                    # row instance is observed.
                    return True
                # NULL read: not observation-relevant on its own.
            elif op.kind == OpKind.PREDICATE_READ:
                rows = obs.predicate_reads.get((tid, op_idx), [])
                for (k, _v) in rows:
                    if k == key:
                        # Predicate-read result includes `key`:
                        # row instance is observed.
                        return True
    return False


def _insert_delete_pairs(sk: Skeleton, obs: Observation, level: str = "strict_ser"):
    """Yield cross-tx (inserter_tid, deleter_tid, key) triples for every
    pair of distinct committed txs (i, j) where the row-instance
    lifecycle pairs `i`'s INSERT with `j`'s DELETE on `key` and the
    system has evidence that `i` precedes `j`.

    Pairing is row-instance-aware (per the recommendation in
    `RED_TEAM_H17_FIX_R2.md`):

    1. The deleter `j` must be a *genuine* cross-tx deleter — its DELETE
       isn't shadowing its own intra-tx INSERT (Probe 4b/7/9 fix).
    2. The inserter `i` must be a *genuine* cross-tx inserter — its
       INSERT survived intra-tx (didn't get shadowed by an own DELETE).
    3. Real-time (or tx-index fallback) must place the inserter before
       the deleter (`commit_ns[i] < start_ns[j]`). Without this evidence,
       the deleter's DELETE may be a no-op against a not-yet-existing
       row, so no constraint fires (Probe 11 / case 18 fix). cp's
       positional model is consistent with this: a DELETE on an unborn
       row is semantically a no-op, and an INSERT after the DELETE
       creates a fresh row instance (Probe 11's T2).

    `level` controls an additional gate (per RED_TEAM_H17_FIX_R3 R4):
      - "si" / "strict_ser": no extra gate; the real-time evidence
        from filter (3) suffices, since SI uses commit-order and
        strict-SER respects real-time.
      - "ser": ADDITIONALLY require a downstream observable read of
        the row instance (`_has_downstream_observation`). cp's
        positional SER model emits an inserter→deleter dependency
        edge only when some tx observes the row; without an
        observation, cp doesn't constrain the order. This avoids the
        SER-level over-strictness reported in
        RED_TEAM_H17_FIX_R3 claim 5 (seed=1 i=83, seed=3 i=37).

    Original failure mode (`RED_TEAM_H17_FIX_R2.md`): the prior fix
    enumerated the full Cartesian product of inserters and deleters
    and constrained every pair, conflating distinct row-instance
    lifecycles (Probe 11) with intra-tx-shadowed DELETEs (Probe 4b)
    and DELETE-before-INSERT no-ops (case 18).

    Aborted txs are filtered by the underlying helpers.
    """
    # Collect candidate keys: every key any committed tx INSERTs or DELETEs.
    keys = set()
    for tid, txn in enumerate(sk.transactions):
        if obs.aborted.get(tid, False):
            continue
        for op in txn.ops:
            if op.kind in (OpKind.INSERT, OpKind.DELETE):
                keys.add(op.key)
    for k in keys:
        inserters = [t for t in _inserters_of_key(sk, obs, k, exclude_tid=-1)
                     if _is_genuine_cross_tx_inserter(sk, t, k)]
        deleters = [tid for (tid, val) in _writers_of_key(sk, obs, k, exclude_tid=-1)
                    if val == DELETE_SENTINEL
                    and _is_genuine_cross_tx_deleter(sk, tid, k)]
        for i in inserters:
            for j in deleters:
                if i == j:
                    continue  # intra-tx INSERT+DELETE handled by effective-state
                if not _ins_before_del_evidence(obs, i, j):
                    continue  # deleter may be no-op against unborn row
                if level == "ser":
                    if not _has_downstream_observation(sk, obs, i, j, k):
                        continue
                yield (i, j, k)


def _is_initially_populated(sk: Skeleton, key: int) -> bool:
    """True if key exists in the universe at history start with value 0.
    False if (a) some tx INSERTs the key (so the harness skips
    pre-populating it), or (b) the key sits outside the declared
    universe `range(sk.n_keys)` and is not insertable. Out-of-range
    keys are not initially populated — they don't exist at all unless
    a tx explicitly INSERTs them. Per RED_TEAM_E13_ROUND11 finding 1."""
    if key < 0 or key >= sk.n_keys:
        return False
    return not any(
        op.kind == OpKind.INSERT and op.key == key
        for txn in sk.transactions for op in txn.ops
    )


def _source_constraint_si(commit, start, j: int, j_is_insert_eff: bool,
                           initially_pop: bool, writers_of_key, insert_eff,
                           reader_tid: int):
    """Build the SI constraint that committed writer `j` is the source-
    of-read for reader at start[reader_tid]: j commits before snapshot,
    no other writer of key in (j, snapshot), and — if j is a pure-WRITE-
    on-insertable writer — some INSERT-effective writer commits before
    j with no DELETE-effective writer between them. Returns a z3
    expression (the conjunction of these constraints), or None if j
    cannot be a source under PG row-state semantics on this key (e.g.
    pure-WRITE-on-insertable but no INSERT-effective writer exists).

    Per HYPOTHESES.md H18 / RED_TEAM_H16_COUNTING_R3 bug B.

    Per RED_TEAM_H18_FIX.md finding 3 (extended): when `j` is a
    pure-WRITE writer on an initially-populated key (j_is_insert_eff=
    False, initially_pop=True), `j`'s WRITE is no-op'd by any
    DELETE-effective writer that commits before `j`. So we additionally
    require: no DELETE-effective writer commits in (-inf, j).
    """
    cond = [commit[j] < start[reader_tid]]
    for (m, _val) in writers_of_key:
        if m == j:
            continue
        cond.append(z3.Or(commit[m] <= commit[j],
                          commit[m] >= start[reader_tid]))
    delete_eff = [m for (m, val) in writers_of_key
                  if val == DELETE_SENTINEL]
    if j_is_insert_eff:
        return z3.And(*cond)
    if initially_pop:
        # Pure-WRITE on initially-populated key: WRITE no-ops if any
        # DELETE-effective writer commits before j (no INSERT-effective
        # writer can re-add an initially-populated key).
        for m in delete_eff:
            if m == j:
                continue
            cond.append(commit[m] >= commit[j])
        return z3.And(*cond)
    # Pure-WRITE-on-insertable: needs an INSERT-effective writer to
    # precede j, with no DELETE-effective writer between (i, j).
    insert_options = []
    for i in insert_eff:
        if i == j:
            continue
        sub = [commit[i] < commit[j]]
        for m in delete_eff:
            if m == i or m == j:
                continue
            sub.append(z3.Or(commit[m] <= commit[i],
                             commit[m] >= commit[j]))
        insert_options.append(z3.And(*sub))
    if not insert_options:
        return None
    cond.append(z3.Or(*insert_options))
    return z3.And(*cond)


def _source_constraint_ser(pos, j: int, j_is_insert_eff: bool,
                            initially_pop: bool, writers_of_key, insert_eff,
                            reader_tid: int):
    """SER analog of `_source_constraint_si` (uses `pos[]` instead of
    start/commit). Per HYPOTHESES.md H18.

    Per RED_TEAM_H18_FIX.md finding 3 (extended): when `j` is a
    pure-WRITE writer on an initially-populated key, additionally
    require no DELETE-effective writer to precede `j` in pos order.
    """
    cond = [pos[j] < pos[reader_tid]]
    for (m, _val) in writers_of_key:
        if m == j:
            continue
        cond.append(z3.Or(pos[m] <= pos[j], pos[m] >= pos[reader_tid]))
    delete_eff = [m for (m, val) in writers_of_key
                  if val == DELETE_SENTINEL]
    if j_is_insert_eff:
        return z3.And(*cond)
    if initially_pop:
        for m in delete_eff:
            if m == j:
                continue
            cond.append(pos[m] >= pos[j])
        return z3.And(*cond)
    insert_options = []
    for i in insert_eff:
        if i == j:
            continue
        sub = [pos[i] < pos[j]]
        for m in delete_eff:
            if m == i or m == j:
                continue
            sub.append(z3.Or(pos[m] <= pos[i], pos[m] >= pos[j]))
        insert_options.append(z3.And(*sub))
    if not insert_options:
        return None
    cond.append(z3.Or(*insert_options))
    return z3.And(*cond)


def _full_key_universe(sk: Skeleton, obs: Observation, tid: int, op_idx: int,
                      observed_by_key: dict) -> set:
    """Return the full key universe for a predicate-read at (tid, op_idx).

    This is `range(sk.n_keys)` ∪ observed result-set keys ∪ keys the
    reader's tx touched ∪ keys any other (committed or not) tx touched
    (cross-tx writes/inserts/deletes). Misses on this set inflated
    SI/SER/strict-SER through R7-R12; the structural fix unifies the
    iteration domain. Per RED_TEAM_E13_ROUND12 finding 1.
    """
    keys = set(range(sk.n_keys)) | set(observed_by_key)
    for j, prev_op in enumerate(sk.transactions[tid].ops):
        if j >= op_idx:
            break
        if prev_op.kind in (OpKind.WRITE, OpKind.INSERT, OpKind.DELETE):
            keys.add(prev_op.key)
    for other_tid, txn in enumerate(sk.transactions):
        if other_tid == tid:
            continue
        for op in txn.ops:
            if op.kind in (OpKind.WRITE, OpKind.INSERT, OpKind.DELETE):
                keys.add(op.key)
    return keys


# ---------- Read-Committed ----------

def check_rc(obs: Observation, timeout_ms: int = 5000) -> tuple[bool, str]:
    """RC: every observed read must return either the initial value 0
    or a value some committed tx wrote. No ordering required."""
    ok, why = _validate_no_sentinel_leak(obs)
    if not ok:
        return False, why
    sk = obs.skeleton
    notes: list[str] = []
    for (tid, op_idx), v in obs.reads.items():
        if obs.aborted.get(tid, False):
            continue
        op = sk.transactions[tid].ops[op_idx]
        own_v = _own_preceding_write(sk, tid, op_idx, op.key)
        if v is None:
            # Absent-key read: consistent iff (a) RYOW from a preceding own
            # DELETE, (b) some committed DELETE of key exists, or (c) key
            # is unborn (some tx INSERTs it). Per RED_TEAM_INSERT_DELETE_FIX
            # rec 4 — closes the "lost row" silent-accept gap.
            if own_v is not None and own_v == DELETE_SENTINEL:
                continue
            if own_v is not None and own_v != DELETE_SENTINEL:
                notes.append(
                    f"read({op.key})=NULL by tx {tid} op {op_idx}: "
                    f"own preceding write yields {own_v}, not absent (RYOW)")
                return False, "; ".join(notes)
            committed_deleter_exists = any(
                w_val == DELETE_SENTINEL
                for (_, w_val) in _writers_of_key(sk, obs, op.key, tid)
            )
            if committed_deleter_exists or not _is_initially_populated(sk, op.key):
                continue
            notes.append(
                f"read({op.key})=NULL by tx {tid} op {op_idx}: "
                f"key is initially populated and no committed tx deletes it")
            return False, "; ".join(notes)
        if own_v is not None and own_v == v:
            continue
        # RYOW (point read): reader has an own preceding write of the
        # key but observed a different value — universal RYOW violation,
        # rejected at every isolation level including RC. Without this,
        # RC silently accepts cross-tx-overwrite-of-own-write reads
        # that SI/SER correctly reject. Per RED_TEAM_E13_ROUND9 finding 2.
        if own_v is not None and own_v != v:
            if own_v == DELETE_SENTINEL:
                notes.append(
                    f"read({op.key})={v} by tx {tid} op {op_idx}: "
                    f"reader own-deleted key but observed value (RYOW)")
            else:
                notes.append(
                    f"read({op.key})={v} by tx {tid} op {op_idx}: "
                    f"own latest write was {own_v} (RYOW)")
            return False, "; ".join(notes)
        # Reader-side RYOW gap (per RED_TEAM_H18_FIX.md finding 3): if
        # reader has an own preceding pure-WRITE-on-insertable of value
        # W on the read key, the read is realizable only if either
        # (a) v == W (RYOW: reader sees own write under serial orders
        # where some inserter precedes it, requiring at minimum that a
        # committed inserter exists), or (b) v == None (no inserter
        # precedes; WRITE no-ops; reader sees absent). v ≠ W with v
        # not None is unrealizable. Reject at every isolation level.
        own_v_cond = _own_preceding_write_conditional(sk, tid, op_idx, op.key)
        if own_v_cond is not None:
            if own_v_cond != v:
                notes.append(
                    f"read({op.key})={v} by tx {tid} op {op_idx}: "
                    f"own preceding pure-WRITE was {own_v_cond} on "
                    f"insertable key (conditional RYOW)")
                return False, "; ".join(notes)
            # own_v_cond == v: at RC, require existence of a committed
            # inserter (or any INSERT-effective writer) of the key —
            # otherwise the WRITE no-ops cross-tx and there is no source.
            ie = _insert_effective_set(sk, obs, op.key, tid)
            if not ie:
                notes.append(
                    f"read({op.key})={v} by tx {tid} op {op_idx}: "
                    f"reader's own pure-WRITE matches but no committed "
                    f"inserter of key (H18: WRITE no-ops on absent row)")
                return False, "; ".join(notes)
            continue
        if v == 0:
            # v=0 is a legitimate initial value only for initially-populated
            # keys. For insertable keys (some tx INSERTs the key), v=0 must
            # be sourced from a committed inserter writing 0. Per
            # RED_TEAM_E13_ROUND8 finding 1.
            if _is_initially_populated(sk, op.key):
                continue
            writers = list(_writers_of_key_value(sk, obs, op.key, 0))
            if not writers:
                notes.append(
                    f"read({op.key})=0 by tx {tid} op {op_idx}: "
                    f"key is insertable and no committed inserter writes 0")
                return False, "; ".join(notes)
            continue
        writers = list(_writers_of_key_value(sk, obs, op.key, v))
        if not writers:
            notes.append(
                f"read({op.key})={v} by tx {tid} op {op_idx}: "
                f"no committed writer of that value")
            return False, "; ".join(notes)
        # H18 propagation to RC (per RED_TEAM_H18_FIX.md finding 2): if
        # the only matching writers are pure-WRITE-on-insertable, RC
        # requires existence of a committed inserter of the key —
        # otherwise the WRITE is a no-op cross-tx and there is no source
        # for v. The constraint at RC is existential, not ordering-based:
        # SI/SER use `_source_constraint_*` which gates on
        # `_insert_effective_set` non-emptiness; RC's existence check
        # must mirror that, otherwise observations with aborted-only
        # inserters silently accept. The pre-fix `_writers_of_key_value`
        # never yielded such writers, so this gate did not exist.
        if not _is_initially_populated(sk, op.key):
            ie = _insert_effective_set(sk, obs, op.key, tid)
            # Are all matching writers pure-WRITE-on-insertable (i.e., not
            # naturally effective)?  If so, require at least one committed
            # inserter of the key.
            all_pure_write = all(
                _tx_effective_state(sk, w, op.key) is None
                for w in writers
            )
            if all_pure_write and not ie:
                notes.append(
                    f"read({op.key})={v} by tx {tid} op {op_idx}: "
                    f"only pure-WRITE-on-insertable writers exist but no "
                    f"committed inserter of key (H18: WRITE no-ops on "
                    f"absent row)")
                return False, "; ".join(notes)

    # Predicate reads under RC: each (k, v) in the result set must have
    # v reachable (= 0 or some committed write of k yields v) AND v
    # must match the predicate. Sets may differ across reads (phantoms
    # are RC-permitted) — *except* read-your-own-writes is universal:
    # any own preceding write/insert/delete contribution must be
    # consistent with the observed result set. Per RED_TEAM_E13_ROUND9
    # finding 1.
    for (tid, op_idx), rows in obs.predicate_reads.items():
        if obs.aborted.get(tid, False):
            continue
        op = sk.transactions[tid].ops[op_idx]
        if op.predicate is None:
            continue
        observed_by_key = dict(rows)
        for (k, v) in rows:
            if not predicate_matches(op.predicate, k, v):
                notes.append(
                    f"predicate_read tx {tid} op {op_idx}: row ({k},{v}) "
                    f"in result set but doesn't match predicate {op.predicate}")
                return False, "; ".join(notes)
            if v == 0:
                # v=0 in pred result is legitimate only for initially-
                # populated keys, or insertable keys where some committed
                # inserter wrote 0. Per RED_TEAM_E13_ROUND8 finding 1.
                if _is_initially_populated(sk, k):
                    continue
                writers = list(_writers_of_key_value(sk, obs, k, 0))
                if not writers:
                    notes.append(
                        f"predicate_read tx {tid} op {op_idx}: row ({k},0) "
                        f"in result but key is insertable and no committed "
                        f"inserter writes 0")
                    return False, "; ".join(notes)
                continue
            # Some committed tx must have written (k, v).
            writers = list(_writers_of_key_value(sk, obs, k, v))
            if not writers:
                notes.append(
                    f"predicate_read tx {tid} op {op_idx}: row ({k},{v}) "
                    f"has no committed writer of that value")
                return False, "; ".join(notes)
        # RYOW for predicate-reads: for every key k the reader has
        # touched, the result set must reflect the reader's own latest
        # write of k.  Initially-populated and insertable keys it has
        # NOT touched can phantom-vary under RC, so we only iterate own
        # touched keys.  Per RED_TEAM_E13_ROUND9 finding 1.
        own_touched_keys = set()
        for j, prev_op in enumerate(sk.transactions[tid].ops):
            if j >= op_idx:
                break
            if prev_op.kind in (OpKind.WRITE, OpKind.INSERT, OpKind.DELETE):
                own_touched_keys.add(prev_op.key)
        for k in own_touched_keys:
            own_v = _own_preceding_write(sk, tid, op_idx, k)
            if own_v is None:
                continue
            if own_v == DELETE_SENTINEL:
                # Reader own-deleted k: must be absent from result.
                if k in observed_by_key:
                    notes.append(
                        f"predicate_read tx {tid} op {op_idx}: row "
                        f"({k},{observed_by_key[k]}) in result but reader "
                        f"own-deleted key {k} (RYOW)")
                    return False, "; ".join(notes)
                continue
            # own_v is a concrete value
            if k in observed_by_key:
                if observed_by_key[k] != own_v:
                    notes.append(
                        f"predicate_read tx {tid} op {op_idx}: key {k} "
                        f"observed {observed_by_key[k]} but own latest "
                        f"write was {own_v} (RYOW)")
                    return False, "; ".join(notes)
                # observed == own_v; predicate-match was checked above
            else:
                # k absent from result: must be because own_v doesn't
                # match the predicate.
                if predicate_matches(op.predicate, k, own_v):
                    notes.append(
                        f"predicate_read tx {tid} op {op_idx}: own write "
                        f"({k},{own_v}) matches predicate but row is "
                        f"missing from result (RYOW)")
                    return False, "; ".join(notes)
    return True, ""


# ---------- Snapshot Isolation ----------

def check_si(obs: Observation, timeout_ms: int = 5000) -> tuple[bool, str]:
    """SI: there exist start_pos and commit_pos for each tx such that:
    - start_pos[i] < commit_pos[i] for committed txs;
    - all commit_pos distinct (total commit order);
    - each tx i's reads come from a snapshot at start_pos[i] (the
      most-recent committed write of each key as of start_pos[i]);
    - WW-conflict: no two committed txs concurrently writing the same key.
    """
    ok, why = _validate_no_sentinel_leak(obs)
    if not ok:
        return False, why
    sk = obs.skeleton
    N = sk.n_txns
    s = z3.Solver()
    s.set("timeout", timeout_ms)
    TS = max(2 * N + 4, 8)

    start = [z3.Int(f"start_{i}") for i in range(N)]
    commit = [z3.Int(f"commit_{i}") for i in range(N)]
    for i in range(N):
        s.add(start[i] >= 0, start[i] < TS)
        s.add(commit[i] >= 0, commit[i] < TS)
        if not obs.aborted.get(i, False):
            s.add(start[i] < commit[i])
    # All start/commit events distinct so boundary cases (commit_ts =
    # start_ts of another tx) cannot occur — otherwise Z3 finds
    # "almost-serial" assignments where commit_ts coincides with the
    # next tx's start_ts and uses the boundary to claim non-visibility.
    s.add(z3.Distinct(*(start + commit)))

    # WW-conflict for committed pairs sharing a write key. Includes
    # WRITE, INSERT, and DELETE — two concurrent INSERTs of the same
    # key, or an INSERT/DELETE pair, also conflict (per
    # RED_TEAM_INSERT_DELETE recommendation 2).
    _WRITING_KINDS = (OpKind.WRITE, OpKind.INSERT, OpKind.DELETE)
    for i in range(N):
        for k in range(i + 1, N):
            if obs.aborted.get(i) or obs.aborted.get(k):
                continue
            shared = (
                {o.key for o in sk.transactions[i].ops if o.kind in _WRITING_KINDS}
                & {o.key for o in sk.transactions[k].ops if o.kind in _WRITING_KINDS}
            )
            if shared:
                s.add(z3.Not(z3.And(start[i] < commit[k],
                                    start[k] < commit[i])))

    # H17 fix (RED_TEAM_H11_FAMILY + R2 narrowing per RED_TEAM_H17_FIX_R2):
    # cross-tx INSERT-before-DELETE on same key, gated on row-instance
    # lifecycle evidence + downstream-observation gate (RED_TEAM_H17_FIX_R3
    # R4 narrowing). The "ser" level applies the observation gate, which
    # is what SI also wants for lattice monotonicity: if SER would
    # accept (because no observable read), SI must also accept. The
    # observation gate is the correct semantics for SI as well — cp's
    # SI model emits commit-order edges only when there's a wr/rw edge
    # backed by an observed read.
    for (ins_tid, del_tid, _k) in _insert_delete_pairs(sk, obs, level="ser"):
        s.add(commit[ins_tid] < commit[del_tid])

    # Predicate-read constraints. For each observed predicate read S
    # by tx i, for every key k: if (k, V) ∈ S then visible value of k
    # at snapshot is V; if k not in S, visible value at snapshot does
    # not match the predicate. Read-your-own-writes (RYOW): if tx i
    # has a preceding write of k, the visible value for the predicate
    # read is the reader's own latest write — a universal property of
    # any isolation level (per RED_TEAM_PREDICATE_A finding).
    for (tid, op_idx), rows in obs.predicate_reads.items():
        if obs.aborted.get(tid, False):
            continue
        op = sk.transactions[tid].ops[op_idx]
        if op.predicate is None:
            continue
        # Per-row pre-pass: every observed row must match the predicate
        # AND have a committed source (initial-state for populated keys,
        # or some committed inserter/writer for the value). The per-key
        # loop below only iterates `range(sk.n_keys)`, so a row whose
        # key sits outside that range would otherwise slip past every
        # check. Per RED_TEAM_E13_ROUND10 finding 1.
        observed_by_key = dict(rows)  # k -> v
        for (k, v_obs) in rows:
            if not predicate_matches(op.predicate, k, v_obs):
                return False, (
                    f"predicate_read tx {tid} op {op_idx}: row "
                    f"({k},{v_obs}) in result but doesn't match "
                    f"predicate {op.predicate}")
            if v_obs == 0 and _is_initially_populated(sk, k):
                continue
            sources = list(_writers_of_key_value(sk, obs, k, v_obs))
            own_v = _own_preceding_write(sk, tid, op_idx, k)
            if own_v == v_obs:
                continue
            if not sources:
                return False, (
                    f"predicate_read tx {tid} op {op_idx}: row "
                    f"({k},{v_obs}) has no committed writer of that value")
        # Iterate the full key universe per RED_TEAM_E13_ROUND12 finding 1:
        # range(n_keys) ∪ observed-result keys ∪ own-touched keys ∪
        # cross-tx-touched keys. Pre-fix some encoders missed cross-tx
        # OOR writes (uniform inflation invisible to the lattice
        # property test).
        for k in _full_key_universe(sk, obs, tid, op_idx, observed_by_key):
            own_v = _own_preceding_write(sk, tid, op_idx, k)
            if own_v is not None:
                # Own preceding DELETE: row is absent at this read regardless
                # of what value the sentinel notionally "matches" against
                # the predicate. Per RED_TEAM_E13_ROUND4 finding 1.
                if own_v == DELETE_SENTINEL:
                    if k in observed_by_key:
                        # Reader sees a row it deleted itself — RYOW violation.
                        s.add(z3.BoolVal(False))
                    # else: absent as expected, no constraint
                    continue
                if k in observed_by_key:
                    if (observed_by_key[k] != own_v
                            or not predicate_matches(op.predicate, k, own_v)):
                        s.add(z3.BoolVal(False))
                else:
                    if predicate_matches(op.predicate, k, own_v):
                        s.add(z3.BoolVal(False))
                continue
            writers = list(_writers_of_key(sk, obs, k, tid))
            if k in observed_by_key:
                v_obs = observed_by_key[k]
                # First: the observed (k, v_obs) must actually satisfy the
                # predicate. Otherwise the result-set is malformed at every
                # level. Per RED_TEAM_E13_ROUND7 finding 1.
                if not predicate_matches(op.predicate, k, v_obs):
                    return False, (
                        f"predicate_read in tx {tid} op {op_idx}: row "
                        f"({k},{v_obs}) in result set but doesn't match "
                        f"predicate {op.predicate} (SI)")
                # Visible value of k at snapshot must be v_obs.
                if v_obs == 0 and _is_initially_populated(sk, k):
                    # Initial 0: no committed writer of k commits before
                    # tid's snapshot.
                    forbids = []
                    for (w_tid, w_val) in writers:
                        if w_val not in (None, 0):
                            forbids.append(commit[w_tid] >= start[tid])
                    if forbids:
                        s.add(z3.And(*forbids))
                else:
                    # Some writer with value v_obs commits before snapshot,
                    # no other writer of k between. For v_obs=0 on an
                    # insertable key, the writer must be an inserter of 0
                    # (per RED_TEAM_E13_ROUND8 finding 1).
                    matching = [(j, val) for (j, val) in writers if val == v_obs]
                    if not matching:
                        return False, (
                            f"predicate_read in tx {tid} op {op_idx}: "
                            f"key {k} observed value {v_obs} but no committed "
                            f"writer of that value (SI)")
                    insert_eff_k = _insert_effective_set(sk, obs, k, tid)
                    initially_pop_k = _is_initially_populated(sk, k)
                    options = []
                    for (j, _) in matching:
                        j_is_ie = j in insert_eff_k
                        opt = _source_constraint_si(
                            commit, start, j, j_is_ie, initially_pop_k,
                            writers, insert_eff_k, tid)
                        if opt is not None:
                            options.append(opt)
                    if not options:
                        return False, (
                            f"predicate_read in tx {tid} op {op_idx}: "
                            f"key {k}={v_obs} no PG-row-state model (SI)")
                    s.add(z3.Or(*options))
            else:
                # k not in S: visible value of k at snapshot doesn't match P.
                # OR k is unborn at the snapshot (insertable keys only).
                non_matching_options = []
                insert_eff_k = _insert_effective_set(sk, obs, k, tid)
                initially_pop_k = _is_initially_populated(sk, k)
                # Option: key was unborn at the reader's snapshot (no
                # INSERT-effective writer commits before start[tid]).
                # Only applies to insertable keys — initially-populated
                # keys always exist. H18: pure-WRITE writers don't bring
                # the row into existence, so "unborn" = no insert_eff.
                if not initially_pop_k:
                    cond = [commit[ins] >= start[tid] for ins in insert_eff_k]
                    non_matching_options.append(
                        z3.And(*cond) if cond else z3.BoolVal(True))
                if initially_pop_k \
                        and not predicate_matches(op.predicate, k, 0):
                    # Visible value is 0 (no committed writer before snapshot).
                    cond = []
                    for (w_tid, w_val) in writers:
                        if w_val not in (None, 0):
                            cond.append(commit[w_tid] >= start[tid])
                    non_matching_options.append(
                        z3.And(*cond) if cond else z3.BoolVal(True))
                for (w_tid, w_val) in writers:
                    if w_val is None or w_val == 0:
                        continue
                    # DELETE always explains absence regardless of predicate;
                    # other writers explain only if their value doesn't match.
                    is_delete = (w_val == DELETE_SENTINEL)
                    if not is_delete and predicate_matches(op.predicate, k, w_val):
                        continue
                    if is_delete:
                        # DELETE option: w_tid commits before reader, no
                        # INSERT-effective writer between (Bug A fix mirror).
                        cond = [commit[w_tid] < start[tid]]
                        for m in insert_eff_k:
                            if m == w_tid:
                                continue
                            cond.append(z3.Or(commit[m] <= commit[w_tid],
                                              commit[m] >= start[tid]))
                        non_matching_options.append(z3.And(*cond))
                    else:
                        # Non-matching writer: source-of-read style
                        # constraint, with H18 precondition for pure-WRITE
                        # on insertable.
                        w_is_ie = w_tid in insert_eff_k
                        opt = _source_constraint_si(
                            commit, start, w_tid, w_is_ie, initially_pop_k,
                            writers, insert_eff_k, tid)
                        if opt is not None:
                            non_matching_options.append(opt)
                if not non_matching_options:
                    return False, (
                        f"predicate_read in tx {tid} op {op_idx}: "
                        f"key {k} not in result but every reachable value "
                        f"matches the predicate (SI)")
                s.add(z3.Or(*non_matching_options))

    # Read constraints: for each observed (committed) read, the value
    # was the most-recent committed write of that key before this tx's
    # snapshot (start_pos[i]). Read-your-own-writes short-circuits.
    for (tid, op_idx), v in obs.reads.items():
        if obs.aborted.get(tid, False):
            continue
        op = sk.transactions[tid].ops[op_idx]

        own_v = _own_preceding_write(sk, tid, op_idx, op.key)
        if v is None:
            # Absent-key read at snapshot start[tid]: consistent iff
            # (a) RYOW from preceding own DELETE, (b) some committed
            # DELETE of key commits before start[tid] with no later
            # INSERT/WRITE between, or (c) key is unborn and no
            # committed INSERT of it commits before start[tid].
            # Per RED_TEAM_INSERT_DELETE_FIX rec 4.
            if own_v is not None and own_v == DELETE_SENTINEL:
                continue
            if own_v is not None and own_v != DELETE_SENTINEL:
                s.add(z3.BoolVal(False))
                continue
            writers_of_key = list(_writers_of_key(sk, obs, op.key, tid))
            insert_eff_k = _insert_effective_set(sk, obs, op.key, tid)
            options = []
            # "Key was unborn at the reader's snapshot" (insertable only).
            # H18: pure-WRITE writers don't bring the row to existence —
            # only INSERT-effective writers do.
            if not _is_initially_populated(sk, op.key):
                cond = [commit[ins] >= start[tid] for ins in insert_eff_k]
                options.append(z3.And(*cond) if cond else z3.BoolVal(True))
            # DELETE-effective writer commits before reader, with no
            # INSERT-effective writer between (Bug A fix: pure-WRITE
            # writers between are no-ops on the absent row).
            for (w_tid, w_val) in writers_of_key:
                if w_val != DELETE_SENTINEL:
                    continue
                cond = [commit[w_tid] < start[tid]]
                for m in insert_eff_k:
                    if m == w_tid:
                        continue
                    cond.append(z3.Or(commit[m] <= commit[w_tid],
                                      commit[m] >= start[tid]))
                options.append(z3.And(*cond))
            if not options:
                return False, (
                    f"read({op.key})=NULL by tx {tid} op {op_idx}: "
                    f"key is initially populated and no committed tx "
                    f"deletes it (SI)")
            s.add(z3.Or(*options))
            continue
        if own_v is not None:
            if own_v == v:
                # tx sees its own write. If own_v came purely from a
                # WRITE on an initially-populated key, the WRITE's
                # effectiveness is cross-tx-conditional: a DELETE-
                # effective writer committing before the reader's
                # snapshot makes the WRITE no-op. Add the constraint
                # that no DELETE-effective writer commits before reader.
                # Per RED_TEAM_H18_FIX.md finding 3 (extended).
                if (own_v != DELETE_SENTINEL
                        and _is_initially_populated(sk, op.key)
                        and _own_preceding_is_pure_write(sk, tid, op_idx, op.key)):
                    writers_of_key = list(_writers_of_key(sk, obs, op.key, tid))
                    for (w_tid, w_val) in writers_of_key:
                        if w_val == DELETE_SENTINEL:
                            s.add(commit[w_tid] >= start[tid])
                continue
            # Else: tx wrote `own_v` but read `v`; observation
            # disagrees with read-your-own-writes (impossible under
            # any isolation level). Mark unsat by adding a vacuous
            # contradiction.
            s.add(z3.BoolVal(False))
            continue
        # Reader-side RYOW gap (per RED_TEAM_H18_FIX.md finding 3): if
        # reader has an own preceding pure-WRITE-on-insertable of value
        # W: under any cross-tx serial composition where some
        # INSERT-effective writer commits before the reader (with no
        # DELETE-effective writer between), the reader's own WRITE is
        # effective and RYOW requires v == W.
        own_v_cond = _own_preceding_write_conditional(sk, tid, op_idx, op.key)
        if own_v_cond is not None:
            if own_v_cond != v:
                s.add(z3.BoolVal(False))
                continue
            # own_v_cond == v: reader sees its own conditional write.
            # Constraint mirrors the pure-WRITE-on-insertable source
            # structure but anchored at the reader's snapshot:
            # ∃ i ∈ insert_eff: commit[i] < start[reader] AND no
            # DELETE-effective writer commits in (commit[i], start[reader]).
            ie = _insert_effective_set(sk, obs, op.key, tid)
            if not ie:
                s.add(z3.BoolVal(False))
                continue
            writers_of_key = list(_writers_of_key(sk, obs, op.key, tid))
            delete_eff = [m for (m, val) in writers_of_key
                          if val == DELETE_SENTINEL]
            insert_options = []
            for i in ie:
                sub = [commit[i] < start[tid]]
                for m in delete_eff:
                    if m == i:
                        continue
                    sub.append(z3.Or(commit[m] <= commit[i],
                                     commit[m] >= start[tid]))
                insert_options.append(z3.And(*sub))
            s.add(z3.Or(*insert_options))
            continue

        # Use the helper that includes INSERT and DELETE writers, per
        # RED_TEAM_INSERT_DELETE recommendation 1.
        writers_of_key = list(_writers_of_key(sk, obs, op.key, tid))
        insert_eff_k = _insert_effective_set(sk, obs, op.key, tid)
        initially_pop_k = _is_initially_populated(sk, op.key)
        if v == 0 and initially_pop_k:
            # Initial 0 on a populated key: no committed writer with
            # non-zero value commits before start[tid].
            forbids = []
            for (w_tid, w_val) in writers_of_key:
                if w_val not in (None, 0):
                    forbids.append(commit[w_tid] >= start[tid])
            if forbids:
                s.add(z3.And(*forbids))
        else:
            # Some committed writer with value v commits before start[tid],
            # and no other writer with a different value of op.key commits
            # between that one and start[tid]. For v=0 on an insertable
            # key, the writer must be an inserter of 0 (per
            # RED_TEAM_E13_ROUND8 finding 1). H18: pure-WRITE writers on
            # insertable keys must additionally have an INSERT-effective
            # writer commit before them.
            origin_options = []
            matching = [(j, val) for (j, val) in writers_of_key if val == v]
            if not matching:
                return False, (
                    f"read({op.key})={v} by tx {tid} op {op_idx}: "
                    f"no committed writer of that value (SI)")
            for j, _ in matching:
                j_is_ie = j in insert_eff_k
                opt = _source_constraint_si(
                    commit, start, j, j_is_ie, initially_pop_k,
                    writers_of_key, insert_eff_k, tid)
                if opt is not None:
                    origin_options.append(opt)
            if not origin_options:
                return False, (
                    f"read({op.key})={v} by tx {tid} op {op_idx}: "
                    f"writer of value exists but no PG-row-state model "
                    f"makes it effective (SI)")
            s.add(z3.Or(*origin_options))

    r = s.check()
    if r == z3.sat:
        return True, ""
    if r == z3.unsat:
        return False, "no SI snapshot assignment exists"
    return False, "SI check timed out"


# ---------- Serializability ----------

def check_ser(obs: Observation, timeout_ms: int = 5000) -> tuple[bool, str]:
    """SER: there exists a total order on committed txs such that each
    read of (k, v) by tx i sees the most-recent write of k by some
    earlier tx in the order (or 0 if none)."""
    ok, why = _validate_no_sentinel_leak(obs)
    if not ok:
        return False, why
    sk = obs.skeleton
    N = sk.n_txns
    s = z3.Solver()
    s.set("timeout", timeout_ms)
    pos = [z3.Int(f"pos_{i}") for i in range(N)]
    for i in range(N):
        s.add(pos[i] >= 0, pos[i] < N)
    s.add(z3.Distinct(*pos))

    # H17 fix at SER level is additionally gated on "the row instance
    # has a downstream observable read" (per RED_TEAM_H17_FIX_R3 R4
    # narrowing). At SER there is no real-time constraint, so the
    # real-time-gated pair from `_insert_delete_pairs` is too strong:
    # without an observable read, cp's positional model has no
    # inserter→deleter dependency edge. With an observable read of the
    # inserter's value (or an absent read after the deleter), cp DOES
    # have a wr/rw edge that forces inserter before deleter — and the
    # encoder mirrors that here. Closes the seed=1 i=83 / seed=3 i=37
    # over-strictness reported in RED_TEAM_H17_FIX_R3 claim 5 while
    # preserving case 48's RC verdict (which has T3's r(1)=50 as the
    # downstream observation).
    for (ins_tid, del_tid, _k) in _insert_delete_pairs(sk, obs, level="ser"):
        s.add(pos[ins_tid] < pos[del_tid])

    for (tid, op_idx), v in obs.reads.items():
        if obs.aborted.get(tid, False):
            continue
        op = sk.transactions[tid].ops[op_idx]

        own_v = _own_preceding_write(sk, tid, op_idx, op.key)
        if v is None:
            # Absent-key read: most-recent preceding committed writer in
            # serial order is a DELETE, OR own preceding DELETE (RYOW),
            # OR key is unborn and no INSERTer precedes. Per
            # RED_TEAM_INSERT_DELETE_FIX rec 4.
            if own_v is not None and own_v == DELETE_SENTINEL:
                continue
            if own_v is not None and own_v != DELETE_SENTINEL:
                s.add(z3.BoolVal(False))
                continue
            writers_of_key = list(_writers_of_key(sk, obs, op.key, tid))
            insert_eff_k = _insert_effective_set(sk, obs, op.key, tid)
            options = []
            # H18: pure-WRITE writers don't bring the row to existence —
            # only INSERT-effective writers do.
            if not _is_initially_populated(sk, op.key):
                cond = [pos[ins] >= pos[tid] for ins in insert_eff_k]
                options.append(z3.And(*cond) if cond else z3.BoolVal(True))
            # DELETE-effective writer commits before reader, with no
            # INSERT-effective writer between (Bug A fix).
            for (w_tid, w_val) in writers_of_key:
                if w_val != DELETE_SENTINEL:
                    continue
                cond = [pos[w_tid] < pos[tid]]
                for m in insert_eff_k:
                    if m == w_tid:
                        continue
                    cond.append(z3.Or(pos[m] <= pos[w_tid], pos[m] >= pos[tid]))
                options.append(z3.And(*cond))
            if not options:
                return False, (
                    f"read({op.key})=NULL by tx {tid} op {op_idx}: "
                    f"key is initially populated and no committed tx "
                    f"deletes it (SER)")
            s.add(z3.Or(*options))
            continue
        if own_v is not None:
            if own_v == v:
                # Per RED_TEAM_H18_FIX.md finding 3 (extended): pure-
                # WRITE on initially-populated key is cross-tx-conditional
                # on no DELETE-effective writer preceding the reader.
                if (own_v != DELETE_SENTINEL
                        and _is_initially_populated(sk, op.key)
                        and _own_preceding_is_pure_write(sk, tid, op_idx, op.key)):
                    writers_of_key = list(_writers_of_key(sk, obs, op.key, tid))
                    for (w_tid, w_val) in writers_of_key:
                        if w_val == DELETE_SENTINEL:
                            s.add(pos[w_tid] >= pos[tid])
                continue
            s.add(z3.BoolVal(False))
            continue
        # Reader-side RYOW gap (per RED_TEAM_H18_FIX.md finding 3).
        own_v_cond = _own_preceding_write_conditional(sk, tid, op_idx, op.key)
        if own_v_cond is not None:
            if own_v_cond != v:
                s.add(z3.BoolVal(False))
                continue
            # own_v_cond == v: ∃ i ∈ insert_eff: pos[i] < pos[reader]
            # AND no DELETE-effective writer in (i, reader).
            ie = _insert_effective_set(sk, obs, op.key, tid)
            if not ie:
                s.add(z3.BoolVal(False))
                continue
            writers_of_key = list(_writers_of_key(sk, obs, op.key, tid))
            delete_eff = [m for (m, val) in writers_of_key
                          if val == DELETE_SENTINEL]
            insert_options = []
            for i in ie:
                sub = [pos[i] < pos[tid]]
                for m in delete_eff:
                    if m == i:
                        continue
                    sub.append(z3.Or(pos[m] <= pos[i],
                                     pos[m] >= pos[tid]))
                insert_options.append(z3.And(*sub))
            s.add(z3.Or(*insert_options))
            continue

        writers_of_key = list(_writers_of_key(sk, obs, op.key, tid))
        insert_eff_k = _insert_effective_set(sk, obs, op.key, tid)
        initially_pop_k = _is_initially_populated(sk, op.key)

        if v == 0 and initially_pop_k:
            forbids = [pos[j] >= pos[tid] for (j, val) in writers_of_key
                       if val not in (None, 0)]
            if forbids:
                s.add(z3.And(*forbids))
        else:
            # For v=0 on insertable key, the writer must be an inserter of
            # 0 (per RED_TEAM_E13_ROUND8 finding 1). H18: pure-WRITE
            # writers on insertable keys must additionally have an
            # INSERT-effective writer precede them.
            matching = [j for (j, val) in writers_of_key if val == v]
            if not matching:
                return False, (
                    f"read({op.key})={v} by tx {tid} op {op_idx}: "
                    f"no committed writer (SER)")
            options = []
            for j in matching:
                j_is_ie = j in insert_eff_k
                opt = _source_constraint_ser(
                    pos, j, j_is_ie, initially_pop_k,
                    writers_of_key, insert_eff_k, tid)
                if opt is not None:
                    options.append(opt)
            if not options:
                return False, (
                    f"read({op.key})={v} by tx {tid} op {op_idx}: "
                    f"writer of value exists but no PG-row-state model "
                    f"makes it effective (SER)")
            s.add(z3.Or(*options))

    # Predicate-read constraints under SER: same logic as SI but using
    # pos[] for ordering instead of start/commit. RYOW per
    # RED_TEAM_PREDICATE_A.
    for (tid, op_idx), rows in obs.predicate_reads.items():
        if obs.aborted.get(tid, False):
            continue
        op = sk.transactions[tid].ops[op_idx]
        if op.predicate is None:
            continue
        # Per-row pre-pass per RED_TEAM_E13_ROUND10 finding 1: every
        # observed row must match the predicate AND have a committed
        # source. Catches rows whose key sits outside `range(n_keys)`,
        # which the per-key loop below skips.
        observed_by_key = dict(rows)
        for (k, v_obs) in rows:
            if not predicate_matches(op.predicate, k, v_obs):
                return False, (
                    f"predicate_read tx {tid} op {op_idx}: row "
                    f"({k},{v_obs}) in result but doesn't match "
                    f"predicate {op.predicate}")
            if v_obs == 0 and _is_initially_populated(sk, k):
                continue
            sources = list(_writers_of_key_value(sk, obs, k, v_obs))
            own_v = _own_preceding_write(sk, tid, op_idx, k)
            if own_v == v_obs:
                continue
            if not sources:
                return False, (
                    f"predicate_read tx {tid} op {op_idx}: row "
                    f"({k},{v_obs}) has no committed writer of that value")
        # Iterate the full key universe per RED_TEAM_E13_ROUND12 finding 1:
        # range(n_keys) ∪ observed-result keys ∪ own-touched keys ∪
        # cross-tx-touched keys. Pre-fix some encoders missed cross-tx
        # OOR writes (uniform inflation invisible to the lattice
        # property test).
        for k in _full_key_universe(sk, obs, tid, op_idx, observed_by_key):
            own_v = _own_preceding_write(sk, tid, op_idx, k)
            if own_v is not None:
                # Own preceding DELETE: absent regardless of predicate.
                # Per RED_TEAM_E13_ROUND4 finding 1.
                if own_v == DELETE_SENTINEL:
                    if k in observed_by_key:
                        s.add(z3.BoolVal(False))
                    continue
                if k in observed_by_key:
                    if (observed_by_key[k] != own_v
                            or not predicate_matches(op.predicate, k, own_v)):
                        s.add(z3.BoolVal(False))
                else:
                    if predicate_matches(op.predicate, k, own_v):
                        s.add(z3.BoolVal(False))
                continue
            writers = list(_writers_of_key(sk, obs, k, tid))
            if k in observed_by_key:
                v_obs = observed_by_key[k]
                if not predicate_matches(op.predicate, k, v_obs):
                    return False, (
                        f"predicate_read tx {tid} op {op_idx}: row "
                        f"({k},{v_obs}) in result set but doesn't match "
                        f"predicate {op.predicate} (SER)")
                if v_obs == 0 and _is_initially_populated(sk, k):
                    forbids = [pos[w] >= pos[tid] for (w, val) in writers
                               if val not in (None, 0)]
                    if forbids:
                        s.add(z3.And(*forbids))
                else:
                    # v=0 on insertable key: writer must be an inserter
                    # of 0 (per RED_TEAM_E13_ROUND8 finding 1). H18:
                    # pure-WRITE writers on insertable keys must
                    # additionally have an INSERT-effective writer
                    # precede them.
                    matching = [(w, val) for (w, val) in writers if val == v_obs]
                    if not matching:
                        return False, (
                            f"predicate_read tx {tid} op {op_idx}: key {k} "
                            f"observed {v_obs} but no committed writer (SER)")
                    insert_eff_k = _insert_effective_set(sk, obs, k, tid)
                    initially_pop_k = _is_initially_populated(sk, k)
                    options = []
                    for (w, _) in matching:
                        w_is_ie = w in insert_eff_k
                        opt = _source_constraint_ser(
                            pos, w, w_is_ie, initially_pop_k,
                            writers, insert_eff_k, tid)
                        if opt is not None:
                            options.append(opt)
                    if not options:
                        return False, (
                            f"predicate_read tx {tid} op {op_idx}: "
                            f"key {k}={v_obs} no PG-row-state model (SER)")
                    s.add(z3.Or(*options))
            else:
                non_matching_options = []
                insert_eff_k = _insert_effective_set(sk, obs, k, tid)
                initially_pop_k = _is_initially_populated(sk, k)
                # Unborn option: insertable key not yet inserted in the
                # serial order before tid. H18: only INSERT-effective
                # writers bring the row to existence.
                if not initially_pop_k:
                    cond = [pos[ins] >= pos[tid] for ins in insert_eff_k]
                    non_matching_options.append(
                        z3.And(*cond) if cond else z3.BoolVal(True))
                if initially_pop_k \
                        and not predicate_matches(op.predicate, k, 0):
                    cond = [pos[w] >= pos[tid] for (w, val) in writers
                            if val not in (None, 0)]
                    non_matching_options.append(
                        z3.And(*cond) if cond else z3.BoolVal(True))
                for (w, val) in writers:
                    if val is None or val == 0:
                        continue
                    is_delete = (val == DELETE_SENTINEL)
                    if not is_delete and predicate_matches(op.predicate, k, val):
                        continue
                    if is_delete:
                        cond = [pos[w] < pos[tid]]
                        for m in insert_eff_k:
                            if m == w:
                                continue
                            cond.append(z3.Or(pos[m] <= pos[w], pos[m] >= pos[tid]))
                        non_matching_options.append(z3.And(*cond))
                    else:
                        w_is_ie = w in insert_eff_k
                        opt = _source_constraint_ser(
                            pos, w, w_is_ie, initially_pop_k,
                            writers, insert_eff_k, tid)
                        if opt is not None:
                            non_matching_options.append(opt)
                if not non_matching_options:
                    return False, (
                        f"predicate_read tx {tid} op {op_idx}: key {k} "
                        f"not in result but every reachable value matches "
                        f"the predicate (SER)")
                s.add(z3.Or(*non_matching_options))

    r = s.check()
    if r == z3.sat:
        return True, ""
    if r == z3.unsat:
        return False, "no serial order explains the reads"
    return False, "SER check timed out"


# ---------- Strict Serializability ----------

def check_strict_ser(obs: Observation, timeout_ms: int = 5000) -> tuple[bool, str]:
    """Strict-SER: serializable AND respects real-time precedence.

    A serial order on committed txs must satisfy SER's read constraints
    AND for any pair (i, k) with commit_ns[i] < start_ns[k], the order
    must place i before k.

    If the harness didn't record real-time observations, we cannot
    distinguish strict-ser from ser; return whatever ser says with a
    note so callers can interpret correctly.
    """
    ok, why = _validate_no_sentinel_leak(obs)
    if not ok:
        return False, why
    if not obs.start_ns or not obs.commit_ns:
        ok, why = check_ser(obs, timeout_ms=timeout_ms)
        return ok, (why or "no realtime obs; equivalent to serializable")

    sk = obs.skeleton
    N = sk.n_txns
    s = z3.Solver()
    s.set("timeout", timeout_ms)
    pos = [z3.Int(f"pos_{i}") for i in range(N)]
    for i in range(N):
        s.add(pos[i] >= 0, pos[i] < N)
    s.add(z3.Distinct(*pos))

    # H17 fix at strict-SER level: real-time-gated pair fires
    # unconditionally — strict-SER is real-time-respecting, so the
    # filter-3 real-time evidence is the right constraint here. See
    # `check_si` for the SI version (commit-order) and `check_ser` for
    # the SER version (additional observation-gate).
    for (ins_tid, del_tid, _k) in _insert_delete_pairs(sk, obs, level="strict_ser"):
        s.add(pos[ins_tid] < pos[del_tid])

    # SER read constraints (same as check_ser, with read-your-own-writes).
    for (tid, op_idx), v in obs.reads.items():
        if obs.aborted.get(tid, False):
            continue
        op = sk.transactions[tid].ops[op_idx]
        own_v_pre = _own_preceding_write(sk, tid, op_idx, op.key)
        if v is None:
            # Absent-key read: same encoding as check_ser (per
            # RED_TEAM_INSERT_DELETE_FIX rec 4).
            if own_v_pre is not None and own_v_pre == DELETE_SENTINEL:
                continue
            if own_v_pre is not None and own_v_pre != DELETE_SENTINEL:
                s.add(z3.BoolVal(False))
                continue
            writers_of_key = list(_writers_of_key(sk, obs, op.key, tid))
            insert_eff_k = _insert_effective_set(sk, obs, op.key, tid)
            options = []
            # H18: pure-WRITE writers don't bring the row to existence —
            # only INSERT-effective writers do.
            if not _is_initially_populated(sk, op.key):
                cond = [pos[ins] >= pos[tid] for ins in insert_eff_k]
                options.append(z3.And(*cond) if cond else z3.BoolVal(True))
            # DELETE-effective writer commits before reader, with no
            # INSERT-effective writer between (Bug A fix).
            for (w_tid, w_val) in writers_of_key:
                if w_val != DELETE_SENTINEL:
                    continue
                cond = [pos[w_tid] < pos[tid]]
                for m in insert_eff_k:
                    if m == w_tid:
                        continue
                    cond.append(z3.Or(pos[m] <= pos[w_tid], pos[m] >= pos[tid]))
                options.append(z3.And(*cond))
            if not options:
                return False, (
                    f"read({op.key})=NULL by tx {tid} op {op_idx}: "
                    f"key is initially populated and no committed tx "
                    f"deletes it (strict-SER)")
            s.add(z3.Or(*options))
            continue
        own_v = _own_preceding_write(sk, tid, op_idx, op.key)
        if own_v is not None:
            if own_v == v:
                # Per RED_TEAM_H18_FIX.md finding 3 (extended).
                if (own_v != DELETE_SENTINEL
                        and _is_initially_populated(sk, op.key)
                        and _own_preceding_is_pure_write(sk, tid, op_idx, op.key)):
                    writers_of_key = list(_writers_of_key(sk, obs, op.key, tid))
                    for (w_tid, w_val) in writers_of_key:
                        if w_val == DELETE_SENTINEL:
                            s.add(pos[w_tid] >= pos[tid])
                continue
            s.add(z3.BoolVal(False))
            continue
        # Reader-side RYOW gap (per RED_TEAM_H18_FIX.md finding 3).
        own_v_cond = _own_preceding_write_conditional(sk, tid, op_idx, op.key)
        if own_v_cond is not None:
            if own_v_cond != v:
                s.add(z3.BoolVal(False))
                continue
            ie = _insert_effective_set(sk, obs, op.key, tid)
            if not ie:
                s.add(z3.BoolVal(False))
                continue
            writers_of_key = list(_writers_of_key(sk, obs, op.key, tid))
            delete_eff = [m for (m, val) in writers_of_key
                          if val == DELETE_SENTINEL]
            insert_options = []
            for i in ie:
                sub = [pos[i] < pos[tid]]
                for m in delete_eff:
                    if m == i:
                        continue
                    sub.append(z3.Or(pos[m] <= pos[i],
                                     pos[m] >= pos[tid]))
                insert_options.append(z3.And(*sub))
            s.add(z3.Or(*insert_options))
            continue
        # Use the helper that includes INSERT and DELETE writers (per
        # RED_TEAM_INSERT_DELETE recommendation 1).
        writers_of_key = list(_writers_of_key(sk, obs, op.key, tid))
        insert_eff_k = _insert_effective_set(sk, obs, op.key, tid)
        initially_pop_k = _is_initially_populated(sk, op.key)
        if v == 0 and initially_pop_k:
            forbids = [pos[j] >= pos[tid] for (j, val) in writers_of_key
                       if val not in (None, 0)]
            if forbids:
                s.add(z3.And(*forbids))
        else:
            # v=0 on insertable key: writer must be an inserter of 0
            # (per RED_TEAM_E13_ROUND8 finding 1). H18: pure-WRITE
            # writers on insertable keys must additionally have an
            # INSERT-effective writer precede them.
            matching = [j for (j, val) in writers_of_key if val == v]
            if not matching:
                return False, (
                    f"read({op.key})={v} by tx {tid} op {op_idx}: "
                    f"no committed writer (strict-SER)")
            options = []
            for j in matching:
                j_is_ie = j in insert_eff_k
                opt = _source_constraint_ser(
                    pos, j, j_is_ie, initially_pop_k,
                    writers_of_key, insert_eff_k, tid)
                if opt is not None:
                    options.append(opt)
            if not options:
                return False, (
                    f"read({op.key})={v} by tx {tid} op {op_idx}: "
                    f"writer of value exists but no PG-row-state model "
                    f"makes it effective (strict-SER)")
            s.add(z3.Or(*options))

    # Predicate-read constraints (mirrors check_ser). RYOW per
    # RED_TEAM_PREDICATE_A.
    for (tid, op_idx), rows in obs.predicate_reads.items():
        if obs.aborted.get(tid, False):
            continue
        op = sk.transactions[tid].ops[op_idx]
        if op.predicate is None:
            continue
        # Per-row pre-pass per RED_TEAM_E13_ROUND10 finding 1.
        observed_by_key = dict(rows)
        for (k, v_obs) in rows:
            if not predicate_matches(op.predicate, k, v_obs):
                return False, (
                    f"predicate_read tx {tid} op {op_idx}: row "
                    f"({k},{v_obs}) in result but doesn't match "
                    f"predicate {op.predicate}")
            if v_obs == 0 and _is_initially_populated(sk, k):
                continue
            sources = list(_writers_of_key_value(sk, obs, k, v_obs))
            own_v = _own_preceding_write(sk, tid, op_idx, k)
            if own_v == v_obs:
                continue
            if not sources:
                return False, (
                    f"predicate_read tx {tid} op {op_idx}: row "
                    f"({k},{v_obs}) has no committed writer of that value")
        # Iterate the full key universe per RED_TEAM_E13_ROUND12 finding 1:
        # range(n_keys) ∪ observed-result keys ∪ own-touched keys ∪
        # cross-tx-touched keys. Pre-fix some encoders missed cross-tx
        # OOR writes (uniform inflation invisible to the lattice
        # property test).
        for k in _full_key_universe(sk, obs, tid, op_idx, observed_by_key):
            own_v = _own_preceding_write(sk, tid, op_idx, k)
            if own_v is not None:
                # Own preceding DELETE: absent regardless of predicate.
                # Per RED_TEAM_E13_ROUND4 finding 1.
                if own_v == DELETE_SENTINEL:
                    if k in observed_by_key:
                        s.add(z3.BoolVal(False))
                    continue
                if k in observed_by_key:
                    if (observed_by_key[k] != own_v
                            or not predicate_matches(op.predicate, k, own_v)):
                        s.add(z3.BoolVal(False))
                else:
                    if predicate_matches(op.predicate, k, own_v):
                        s.add(z3.BoolVal(False))
                continue
            writers = list(_writers_of_key(sk, obs, k, tid))
            if k in observed_by_key:
                v_obs = observed_by_key[k]
                if not predicate_matches(op.predicate, k, v_obs):
                    return False, (
                        f"predicate_read tx {tid} op {op_idx}: row "
                        f"({k},{v_obs}) in result set but doesn't match "
                        f"predicate {op.predicate} (strict-SER)")
                if v_obs == 0 and _is_initially_populated(sk, k):
                    forbids = [pos[w] >= pos[tid] for (w, val) in writers
                               if val not in (None, 0)]
                    if forbids:
                        s.add(z3.And(*forbids))
                else:
                    # v=0 on insertable key: writer must be an inserter
                    # of 0 (per RED_TEAM_E13_ROUND8 finding 1). H18:
                    # pure-WRITE writers on insertable keys must
                    # additionally have an INSERT-effective writer
                    # precede them.
                    matching = [(w, val) for (w, val) in writers if val == v_obs]
                    if not matching:
                        return False, (
                            f"predicate_read tx {tid} op {op_idx}: key {k} "
                            f"observed {v_obs} but no committed writer (strict-SER)")
                    insert_eff_k = _insert_effective_set(sk, obs, k, tid)
                    initially_pop_k = _is_initially_populated(sk, k)
                    options = []
                    for (w, _) in matching:
                        w_is_ie = w in insert_eff_k
                        opt = _source_constraint_ser(
                            pos, w, w_is_ie, initially_pop_k,
                            writers, insert_eff_k, tid)
                        if opt is not None:
                            options.append(opt)
                    if not options:
                        return False, (
                            f"predicate_read tx {tid} op {op_idx}: "
                            f"key {k}={v_obs} no PG-row-state model (strict-SER)")
                    s.add(z3.Or(*options))
            else:
                non_matching_options = []
                insert_eff_k = _insert_effective_set(sk, obs, k, tid)
                initially_pop_k = _is_initially_populated(sk, k)
                # Unborn option: H18 — only INSERT-effective writers
                # bring the row to existence.
                if not initially_pop_k:
                    cond = [pos[ins] >= pos[tid] for ins in insert_eff_k]
                    non_matching_options.append(
                        z3.And(*cond) if cond else z3.BoolVal(True))
                if initially_pop_k \
                        and not predicate_matches(op.predicate, k, 0):
                    cond = [pos[w] >= pos[tid] for (w, val) in writers
                            if val not in (None, 0)]
                    non_matching_options.append(
                        z3.And(*cond) if cond else z3.BoolVal(True))
                for (w, val) in writers:
                    if val is None or val == 0:
                        continue
                    is_delete = (val == DELETE_SENTINEL)
                    if not is_delete and predicate_matches(op.predicate, k, val):
                        continue
                    if is_delete:
                        cond = [pos[w] < pos[tid]]
                        for m in insert_eff_k:
                            if m == w:
                                continue
                            cond.append(z3.Or(pos[m] <= pos[w], pos[m] >= pos[tid]))
                        non_matching_options.append(z3.And(*cond))
                    else:
                        w_is_ie = w in insert_eff_k
                        opt = _source_constraint_ser(
                            pos, w, w_is_ie, initially_pop_k,
                            writers, insert_eff_k, tid)
                        if opt is not None:
                            non_matching_options.append(opt)
                if not non_matching_options:
                    return False, (
                        f"predicate_read tx {tid} op {op_idx}: key {k} "
                        f"not in result but every reachable value matches (strict-SER)")
                s.add(z3.Or(*non_matching_options))

    # Real-time precedence: if i committed before k started, i must
    # precede k in the serial order.
    for i in range(N):
        if obs.aborted.get(i):
            continue
        ci = obs.commit_ns.get(i)
        if ci is None:
            continue
        for k in range(N):
            if i == k or obs.aborted.get(k):
                continue
            sk_ns = obs.start_ns.get(k)
            if sk_ns is None:
                continue
            if ci < sk_ns:
                s.add(pos[i] < pos[k])

    r = s.check()
    if r == z3.sat:
        return True, ""
    if r == z3.unsat:
        return False, "no real-time-respecting serial order"
    return False, "strict-SER check timed out"


# ---------- Top-level classifier ----------

LATTICE = [
    ("strict-serializable", check_strict_ser),
    ("serializable", check_ser),
    ("snapshot-isolation", check_si),
    ("read-committed", check_rc),
]


def classify(obs: Observation, timeout_ms: int = 5000) -> InferenceVerdict:
    per_model: dict[str, bool] = {}
    notes: list[str] = []
    for name, fn in LATTICE:
        ok, why = fn(obs, timeout_ms=timeout_ms)
        per_model[name] = ok
        if not ok and why:
            notes.append(f"{name}: {why}")

    strongest = None
    for name, _ in LATTICE:
        if per_model.get(name):
            strongest = name
            break
    return InferenceVerdict(
        strongest_consistency=strongest,
        per_model=per_model,
        notes=notes,
    )
