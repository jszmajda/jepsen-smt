"""Minimal SI-anomaly checker over Observations.

Given a Skeleton + the values reads observed when run against a SUT,
classify the run: legal under SI, exhibits anomaly X, ambiguous.

This is the POC oracle — Long Fork, write skew, G2-item, lost update,
read skew, G1a are detected directly from the observed read values
plus the skeleton structure. Not full Elle; just enough for E1/E5.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from .harness import Observation
from .model import OpKind, Skeleton, canonicalize_predicate


class Verdict(Enum):
    LEGAL_SI = "legal-si"
    WRITE_SKEW = "write-skew"
    G2_ITEM = "g2-item"
    LOST_UPDATE = "lost-update"
    READ_SKEW = "read-skew"
    LONG_FORK = "long-fork"
    G1A_ABORTED_READ = "g1a-aborted-read"
    PHANTOM_READ = "phantom-read"
    LEGAL_BUT_DEGENERATE = "legal-but-degenerate"  # one or more txs failed to execute their reads
    DEGENERATE_NO_PERSISTENCE = "degenerate-no-persistence"  # writes didn't survive commit
    AMBIGUOUS = "ambiguous"
    AMBIGUOUS_FAILED = "ambiguous-failed"  # SUT errored / nothing committed


@dataclass
class OracleResult:
    verdict: Verdict
    details: dict = field(default_factory=dict)


def classify(obs: Observation) -> OracleResult:
    """Look at observed reads + which txs committed; emit a verdict.

    Detection order: aborted-read first (reads of values from aborted
    txs), then write-skew, then G2-item, then lost-update, then
    read-skew. If none match and at least one tx committed, return
    LEGAL_SI.
    """
    sk = obs.skeleton

    # If every transaction aborted or errored out, we can't classify.
    committed = [tid for tid in range(sk.n_txns) if not obs.aborted.get(tid, False)]
    if not committed:
        return OracleResult(Verdict.AMBIGUOUS_FAILED, {"error": obs.error})

    # Degenerate-run check (added per RED_TEAM_E11 finding): if any
    # transaction in the skeleton was *expected* to perform reads but
    # recorded zero observations, the run never actually exercised
    # concurrency. Classifying it as "legal" would conflate
    # "isolation prevented an anomaly" with "the SUT serialized
    # everything before either tx could read." SQLite's writer-lock
    # under our harness produces this pattern for tx 1.
    degenerate_txs = []
    for tid, txn in enumerate(sk.transactions):
        expected_reads = sum(1 for o in txn.ops if o.kind == OpKind.READ)
        if expected_reads == 0:
            continue
        actual_reads = sum(1 for (t, _) in obs.reads if t == tid)
        if actual_reads == 0:
            degenerate_txs.append({
                "tid": tid,
                "expected_reads": expected_reads,
                "actual_reads": 0,
                "aborted": obs.aborted.get(tid, False),
            })
    if degenerate_txs:
        return OracleResult(
            Verdict.LEGAL_BUT_DEGENERATE,
            {"degenerate_txs": degenerate_txs, "error": obs.error},
        )

    # Write-persistence check (per RED_TEAM_E11 finding): if at least
    # one committed tx wrote a non-zero value but the final-state read
    # shows every key still at the initial 0, the SUT silently dropped
    # all writes — a hallmark of the no-op stub. The oracle should not
    # rate that identically to a real SUT.
    nonzero_attempted = any(
        o.kind == OpKind.WRITE and o.value not in (None, 0)
        for tid in committed
        for o in sk.transactions[tid].ops
    )
    if nonzero_attempted and obs.final_state:
        any_visible = any(v not in (None, 0) for v in obs.final_state.values())
        if not any_visible:
            return OracleResult(
                Verdict.DEGENERATE_NO_PERSISTENCE,
                {"final_state": dict(obs.final_state),
                 "error": obs.error},
            )

    # G1a: any committed reader saw a value that only the aborted writer wrote?
    aborted_writes = _writes_per_tx(sk, only_aborted=True, obs=obs)
    if aborted_writes:
        for (tid, op_idx), val in obs.reads.items():
            if val is None or obs.aborted.get(tid, False):
                continue
            op = sk.transactions[tid].ops[op_idx]
            for atid, key_val_pairs in aborted_writes.items():
                for k, v in key_val_pairs:
                    if k == op.key and v == val and val != 0:
                        return OracleResult(Verdict.G1A_ABORTED_READ,
                                            {"reader": tid, "aborted_writer": atid,
                                             "key": k, "value": val})

    # Phantom read: same tx does two predicate reads with the same
    # predicate, gets different result sets. Under SI snapshot is fixed,
    # so result sets MUST match; under RC they may differ.
    ph = _detect_phantom_read(obs)
    if ph is not None:
        return OracleResult(Verdict.PHANTOM_READ, ph)

    # Write skew: pair of committed concurrent txs sharing a read,
    # writing disjoint keys, neither read the other's write.
    ws = _detect_write_skew(obs)
    if ws is not None:
        return OracleResult(Verdict.WRITE_SKEW, ws)

    # G2-item: anti-dep cycle on items (T0 reads X writes Y; T1 reads Y writes X)
    g2 = _detect_g2_item(obs)
    if g2 is not None:
        return OracleResult(Verdict.G2_ITEM, g2)

    # Lost update: two committed txs both did read-modify-write on the same key
    # and both writes "stuck" but neither read the other's write.
    lu = _detect_lost_update(obs)
    if lu is not None:
        return OracleResult(Verdict.LOST_UPDATE, lu)

    return OracleResult(Verdict.LEGAL_SI)


def _writes_per_tx(sk: Skeleton, only_aborted: bool, obs: Observation) -> dict[int, list[tuple[int, int]]]:
    out: dict[int, list[tuple[int, int]]] = {}
    for tid, txn in enumerate(sk.transactions):
        if only_aborted and not obs.aborted.get(tid, False):
            continue
        if not only_aborted and obs.aborted.get(tid, False):
            continue
        kvs = [(o.key, o.value) for o in txn.ops if o.kind == OpKind.WRITE]
        if kvs:
            out[tid] = kvs
    return out


def _detect_write_skew(obs: Observation) -> dict | None:
    sk = obs.skeleton
    for i in range(sk.n_txns):
        if obs.aborted.get(i, False):
            continue
        reads_i = {o.key for _, o in sk.reads(i)}
        writes_i = {o.key for _, o in sk.writes(i)}
        if not reads_i or not writes_i:
            continue
        for k in range(i + 1, sk.n_txns):
            if obs.aborted.get(k, False):
                continue
            reads_k = {o.key for _, o in sk.reads(k)}
            writes_k = {o.key for _, o in sk.writes(k)}
            if not reads_k or not writes_k:
                continue
            shared_reads = reads_i & reads_k
            disjoint_writes = bool(writes_i and writes_k) and not (writes_i & writes_k)
            ww_anti_i_k = bool(writes_i & reads_k)  # i writes what k reads
            ww_anti_k_i = bool(writes_k & reads_i)  # k writes what i reads
            if not (shared_reads and disjoint_writes and ww_anti_i_k and ww_anti_k_i):
                continue
            # Check that neither saw the other's write of the read-then-written key.
            if _saw_other_write(obs, sk, i, k) or _saw_other_write(obs, sk, k, i):
                continue
            return {"tx_a": i, "tx_b": k,
                    "shared_reads": list(shared_reads),
                    "writes_a": list(writes_i),
                    "writes_b": list(writes_k)}
    return None


def _detect_g2_item(obs: Observation) -> dict | None:
    sk = obs.skeleton
    for i in range(sk.n_txns):
        if obs.aborted.get(i, False):
            continue
        reads_i = {o.key for _, o in sk.reads(i)}
        writes_i = {o.key for _, o in sk.writes(i)}
        for k in range(sk.n_txns):
            if i == k or obs.aborted.get(k, False):
                continue
            reads_k = {o.key for _, o in sk.reads(k)}
            writes_k = {o.key for _, o in sk.writes(k)}
            cross_a = reads_i & writes_k
            cross_b = reads_k & writes_i
            if not (cross_a and cross_b):
                continue
            if _saw_other_write(obs, sk, i, k) or _saw_other_write(obs, sk, k, i):
                continue
            return {"tx_a": i, "tx_b": k,
                    "i_reads_k_writes": list(cross_a),
                    "k_reads_i_writes": list(cross_b)}
    return None


def _detect_phantom_read(obs: Observation) -> dict | None:
    """Same tx, same predicate, two reads with different result sets.

    Under SI the snapshot is fixed at tx start, so any predicate read
    in tx i should return the set of (k, v) rows committed before
    start(i) that match the predicate — and that's the same set every
    time. Different sets within a single tx is a phantom.
    """
    sk = obs.skeleton
    for tid in range(sk.n_txns):
        if obs.aborted.get(tid, False):
            continue
        # Find pairs of predicate reads in this tx with same predicate.
        # Predicates are compared in canonical form so that
        # semantically-equal-but-tuple-unequal predicates ((eq,v,5)
        # vs (range,v,5,5); (in_set,v,(1,2)) vs (in_set,v,(2,1))) match.
        pred_reads = []
        for j, op in enumerate(sk.transactions[tid].ops):
            if op.kind == OpKind.PREDICATE_READ:
                rows = obs.predicate_reads.get((tid, j))
                if rows is not None:
                    pred_reads.append(
                        (j, canonicalize_predicate(op.predicate), rows))
        for i in range(len(pred_reads)):
            for k in range(i + 1, len(pred_reads)):
                j_i, pred_i, rows_i = pred_reads[i]
                j_k, pred_k, rows_k = pred_reads[k]
                if pred_i != pred_k:
                    continue
                if set(rows_i) != set(rows_k):
                    return {
                        "tx": tid,
                        "predicate": pred_i,
                        "first_op_idx": j_i,
                        "second_op_idx": j_k,
                        "first_set": rows_i,
                        "second_set": rows_k,
                    }
    return None


def _detect_lost_update(obs: Observation) -> dict | None:
    sk = obs.skeleton
    for i in range(sk.n_txns):
        if obs.aborted.get(i, False):
            continue
        # tx i must read-then-write the same key
        rw_keys_i = _rmw_keys(sk, i)
        if not rw_keys_i:
            continue
        for k in range(i + 1, sk.n_txns):
            if obs.aborted.get(k, False):
                continue
            rw_keys_k = _rmw_keys(sk, k)
            shared = rw_keys_i & rw_keys_k
            if not shared:
                continue
            # Neither saw the other's write
            if _saw_other_write(obs, sk, i, k) or _saw_other_write(obs, sk, k, i):
                continue
            return {"tx_a": i, "tx_b": k, "shared_keys": list(shared)}
    return None


def _rmw_keys(sk: Skeleton, tid: int) -> set[int]:
    """Keys that tx tid reads then writes."""
    txn = sk.transactions[tid]
    seen_read = set()
    rw = set()
    for op in txn.ops:
        if op.kind == OpKind.READ:
            seen_read.add(op.key)
        elif op.kind == OpKind.WRITE and op.key in seen_read:
            rw.add(op.key)
    return rw


def _saw_other_write(obs: Observation, sk: Skeleton, reader: int, writer: int) -> bool:
    """True if `reader` observed any value the only `writer` wrote."""
    writer_writes = {(o.key, o.value)
                     for o in sk.transactions[writer].ops
                     if o.kind == OpKind.WRITE}
    for (tid, op_idx), val in obs.reads.items():
        if tid != reader or val is None:
            continue
        op = sk.transactions[reader].ops[op_idx]
        for k, v in writer_writes:
            if op.key == k and v == val and val != 0:
                return True
    return False
