"""E13 step 1: capture Elle ground-truth verdicts on the 6 textbook
anomaly fixtures.

For each fixture, synthesize plausible observations under SI semantics
(each read returns the most-recent committed write before the reading
tx started, or 0 for initial), run through the Elle bridge, and
record the verdict alongside the textbook's documented `legal_under`
property.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "fixtures"))
import textbook_anomalies as tb

from jepsen_smt.elle_bridge import classify_batch
from jepsen_smt.harness import Observation
from jepsen_smt.model import Op, OpKind, Skeleton, Transaction


def fixture_to_skeleton_obs(f) -> tuple[Skeleton, Observation]:
    """Convert a textbook Fixture into our Skeleton + synthesized Observation.

    The fixture uses 1-indexed tids and keys; we 0-index. Each read's
    observed value is the most-recent committed write of that key by
    another tx whose commit_pos < this tx's start_pos in the schedule
    (or 0 for initial).
    """
    tid_map = {t[0]: i for i, t in enumerate(f.transactions)}
    keys = sorted({op[1] for _, ops in f.transactions
                   for op in ops if len(op) > 1 and op[1] is not None})
    key_map = {k: i for i, k in enumerate(keys)}
    n_keys = len(keys)

    txns = []
    for orig_tid, ops in f.transactions:
        my_tid = tid_map[orig_tid]
        new_ops = []
        for op_tup in ops:
            kind = op_tup[0]
            if kind == "r":
                new_ops.append(Op.r(key_map[op_tup[1]]))
            elif kind == "w":
                new_ops.append(Op.w(key_map[op_tup[1]], op_tup[2]))
            elif kind == "abort":
                new_ops.append(Op.abort())
        txns.append(Transaction(my_tid, new_ops))

    sk = Skeleton(transactions=txns, n_keys=n_keys)

    # Schedule positions
    schedule = [(tid_map[t], j) for (t, j) in f.schedule]
    n_txns = sk.n_txns
    start_pos = {}
    commit_pos = {}
    for step_idx, (tid, _) in enumerate(schedule):
        if tid not in start_pos:
            start_pos[tid] = step_idx
        commit_pos[tid] = step_idx

    obs = Observation(skeleton=sk, sut="synth-textbook")
    for tid in range(n_txns):
        obs.aborted[tid] = any(
            op.kind == OpKind.ABORT for op in sk.transactions[tid].ops
        )
        # Use schedule positions as proxy real-time: these are
        # monotonic integers, which is all strict-ser needs.
        obs.start_ns[tid] = start_pos[tid]
        obs.commit_ns[tid] = commit_pos[tid]

    for reader_tid in range(n_txns):
        for op_idx, op in enumerate(sk.transactions[reader_tid].ops):
            if op.kind != OpKind.READ:
                continue
            best_pos = -1
            best_val = 0
            for writer_tid in range(n_txns):
                if writer_tid == reader_tid:
                    continue
                if obs.aborted.get(writer_tid):
                    continue
                if commit_pos[writer_tid] >= start_pos[reader_tid]:
                    continue
                for w_op in sk.transactions[writer_tid].ops:
                    if w_op.kind == OpKind.WRITE and w_op.key == op.key:
                        if commit_pos[writer_tid] > best_pos:
                            best_pos = commit_pos[writer_tid]
                            best_val = w_op.value
            obs.reads[(reader_tid, op_idx)] = best_val
    return sk, obs


def main() -> int:
    print("E13 step 1: Elle ground-truth verdicts on the textbook fixtures\n")
    out_path = Path("runs/e13/ground_truth.jsonl")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out = out_path.open("w")

    print("Building (Skeleton, Observation) per fixture and batch-classifying...")
    pairs = [(f, *fixture_to_skeleton_obs(f)) for f in tb.ALL]
    obs_list = [p[2] for p in pairs]
    verdicts = classify_batch(obs_list, timeout_s=300.0)

    print(f"\n{'fixture':22s}  {'textbook legal_under':28s}  "
          f"{'Elle strongest':22s}  agree?")
    print("-" * 90)
    agree = 0
    total = 0
    for (f, sk, obs), v in zip(pairs, verdicts):
        elle_str = v.strongest_consistency or "(none)"
        textbook_legal = ", ".join(f.legal_under) if f.legal_under else "(none)"
        elle_normalized = {
            "strict-serializable": "SER",
            "serializable": "SER",
            "snapshot-isolation": "SI",
            "read-committed": "RC",
        }.get(elle_str, elle_str)
        agrees = elle_normalized in f.legal_under or (
            not f.legal_under and elle_normalized == "(none)"
        )
        marker = "OK" if agrees else "DIFFER"
        if agrees:
            agree += 1
        total += 1
        print(f"  {f.name:22s}  {textbook_legal:28s}  "
              f"{elle_str:22s}  {marker}")
        out.write(json.dumps({
            "fixture": f.name,
            "textbook_exhibits": list(f.exhibits),
            "textbook_violates": list(f.violates),
            "textbook_legal_under": list(f.legal_under),
            "elle_strongest": elle_str,
            "elle_per_model": v.per_model,
            "elle_anomaly_types": v.anomaly_types,
            "agrees": agrees,
        }) + "\n")
    out.close()
    print(f"\n{agree}/{total} agree with textbook")
    print(f"records: {out_path}")
    return 0 if agree == total else 1


if __name__ == "__main__":
    sys.exit(main())
