"""Round-7 hostile fuzzer.

Goals:
  * 3 fresh seeds (31337, 65535, 13).
  * Aggressive shapes: long chains (8+ ops), many-tx (8+), pred-only,
    mixed point+pred, edge ints (INT_MIN, INT_MAX, 0, large negatives).
  * Compare E13 vs Elle-cp (closed-predicate) and Elle-rw (rw-register).
  * Look for cp-stronger probes (cp says weaker model than E13: that's
    an E13 false-positive ⇒ overturn). cp-stronger means:
        cp returns SER but E13 returns SI/RC/None ⇒ POSSIBLE OVERTURN
  * Look for E13 silent-accepting genuine anomalies (NULL on populated
    key with no deleter, etc.) — would be reported via Elle disagreement.

Output: jsonl per case + summary.
"""
from __future__ import annotations
import argparse
import json
import os
import random
import sys
import time
from pathlib import Path
from typing import Optional

from jepsen_smt.model import Op, OpKind, Skeleton, Transaction
from jepsen_smt.harness import Observation, run_postgres_scheduled
from jepsen_smt.elle_bridge import classify_batch as elle_classify_batch
from jepsen_smt.inference import classify as e13_classify

INT_MIN = -2**31
INT_MAX = 2**31 - 1


PRED_VARIANTS = [
    ('all',),
    ('eq', 'v', 100),
    ('eq', 'v', INT_MIN),
    ('eq', 'v', INT_MAX),
    ('neq', 'v', 0),
    ('gt', 'v', 0),
    ('lt', 'v', 0),
    ('range', 'v', -100, 100),
    ('in_set', 'v', (1, 2, 3)),
    ('eq', 'k', 0),
]

EDGE_VALUES = [INT_MIN, -1000, -2, -1, 0, 1, 2, 100, 1000, INT_MAX]


def _has_duplicate_write_values(sk):
    """Closed-predicate barfs on multiple writes of the same value (it
    needs unique value→tx attribution). Detect duplicates per key."""
    from collections import defaultdict
    by_key = defaultdict(list)
    for txn in sk.transactions:
        for op in txn.ops:
            if op.kind in (OpKind.WRITE, OpKind.INSERT) and op.value is not None:
                by_key[op.key].append(op.value)
    for k, vs in by_key.items():
        if 0 in vs:
            return True  # collides with initial 0
        if len(vs) != len(set(vs)):
            return True
    return False


def shape_long_idl_chain(rng):
    """T0: alternating INSERT/DELETE on a single insertable key (>=8 ops),
    T1: reads it after T0 commits."""
    n_alts = rng.randint(8, 12)
    target = 0
    ops = []
    present = False
    for i in range(n_alts):
        if i % 2 == 0:
            v = rng.choice(EDGE_VALUES)
            ops.append(Op.insert(target, v) if not present else Op.w(target, v))
            present = True
        else:
            ops.append(Op.delete(target))
            present = False
    sk = Skeleton([
        Transaction(0, ops),
        Transaction(1, [Op.r(target)]),
    ], n_keys=1)
    schedule = [
        ("begin", 0),
        *(("op", 0, i) for i in range(len(ops))),
        ("commit", 0),
        ("begin", 1),
        ("op", 1, 0),
        ("commit", 1),
    ]
    return sk, schedule


def shape_many_tx_writers(rng, n_writers=8):
    """N writers each insert/delete/write a different key, then a final reader pred-reads."""
    n_writers = max(8, n_writers)
    ops_per_writer = []
    for i in range(n_writers):
        kind = rng.choice(["insert", "delete", "write"])
        if kind == "insert":
            ops_per_writer.append([Op.insert(i, rng.choice(EDGE_VALUES))])
        elif kind == "delete":
            ops_per_writer.append([Op.delete(i)])
        else:
            ops_per_writer.append([Op.w(i, rng.choice(EDGE_VALUES))])
    pred = rng.choice(PRED_VARIANTS)
    txns = [Transaction(i, ops) for i, ops in enumerate(ops_per_writer)]
    txns.append(Transaction(n_writers, [Op.pr(pred)]))
    sk = Skeleton(txns, n_keys=n_writers)
    schedule = []
    for i in range(n_writers):
        schedule.extend([("begin", i), ("op", i, 0), ("commit", i)])
    schedule.append(("begin", n_writers))
    schedule.append(("op", n_writers, 0))
    schedule.append(("commit", n_writers))
    return sk, schedule


def shape_pred_only(rng):
    """All txs do nothing but pred-read."""
    n = rng.randint(3, 6)
    pred = rng.choice(PRED_VARIANTS)
    txns = [Transaction(i, [Op.pr(pred)]) for i in range(n)]
    sk = Skeleton(txns, n_keys=3)
    schedule = []
    for i in range(n):
        schedule.extend([("begin", i), ("op", i, 0), ("commit", i)])
    return sk, schedule


def shape_mixed_point_pred(rng):
    """T0: r(k), pr(p). T1: w(k, v) interleaved between."""
    pred = rng.choice(PRED_VARIANTS)
    val = rng.choice(EDGE_VALUES)
    sk = Skeleton([
        Transaction(0, [Op.r(0), Op.pr(pred), Op.r(0), Op.pr(pred)]),
        Transaction(1, [Op.w(0, val)]),
    ], n_keys=2)
    schedule = [
        ("begin", 0), ("op", 0, 0), ("op", 0, 1),
        ("begin", 1), ("op", 1, 0), ("commit", 1),
        ("op", 0, 2), ("op", 0, 3), ("commit", 0),
    ]
    return sk, schedule


def shape_complex_5tx(rng):
    """5 overlapping txs with complex commit interleavings."""
    pred = rng.choice(PRED_VARIANTS)
    sk = Skeleton([
        Transaction(0, [Op.r(0), Op.pr(pred)]),
        Transaction(1, [Op.w(0, rng.choice(EDGE_VALUES))]),
        Transaction(2, [Op.delete(0), Op.insert(0, rng.choice(EDGE_VALUES))]),
        Transaction(3, [Op.r(0), Op.r(1)]),
        Transaction(4, [Op.pr(pred)]),
    ], n_keys=2)
    # All begin, interleave ops, commit in different order
    schedule = [
        ("begin", 0), ("begin", 1), ("begin", 2), ("begin", 3), ("begin", 4),
        ("op", 0, 0), ("op", 1, 0), ("commit", 1),
        ("op", 2, 0), ("op", 2, 1), ("commit", 2),
        ("op", 0, 1), ("op", 3, 0), ("op", 3, 1), ("op", 4, 0),
        ("commit", 0), ("commit", 3), ("commit", 4),
    ]
    return sk, schedule


def shape_w_after_d_crosstx(rng):
    """T0 INSERT(k,5), T0 DELETE(k), T0 w(k, 7) — under PG that ends absent.
    T1 reads after T0 commits."""
    target = 0
    sk = Skeleton([
        Transaction(0, [Op.insert(target, 5), Op.delete(target), Op.w(target, 7)]),
        Transaction(1, [Op.r(target)]),
    ], n_keys=1)
    schedule = [
        ("begin", 0), ("op", 0, 0), ("op", 0, 1), ("op", 0, 2), ("commit", 0),
        ("begin", 1), ("op", 1, 0), ("commit", 1),
    ]
    return sk, schedule


SHAPES = [
    ("long_idl_chain", shape_long_idl_chain),
    ("many_tx_writers", shape_many_tx_writers),
    ("pred_only", shape_pred_only),
    ("mixed_point_pred", shape_mixed_point_pred),
    ("complex_5tx", shape_complex_5tx),
    ("w_after_d_crosstx", shape_w_after_d_crosstx),
]


def normalize(name):
    if name is None:
        return "(none)"
    if name in ("strict-serializable", "serializable"):
        return "ser"
    if name == "snapshot-isolation":
        return "si"
    if name == "read-committed":
        return "rc"
    return name


# Lattice rank: stronger -> bigger number
RANK = {"(none)": 0, "rc": 1, "si": 2, "ser": 3}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", nargs="+", type=int, default=[31337, 65535, 13])
    ap.add_argument("--per-seed", type=int, default=50)
    ap.add_argument("--isolation", default="REPEATABLE READ",
                    choices=["REPEATABLE READ", "READ COMMITTED"])
    ap.add_argument("--out", default="runs/r7/fuzz.jsonl")
    args = ap.parse_args()

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    cases = []
    for seed in args.seeds:
        rng = random.Random(seed)
        for i in range(args.per_seed):
            shape_name, shape_fn = rng.choice(SHAPES)
            attempts = 0
            sk, schedule = None, None
            while attempts < 10:
                try:
                    sk, schedule = shape_fn(rng)
                    if not _has_duplicate_write_values(sk):
                        break
                except Exception:
                    pass
                attempts += 1
                sk, schedule = None, None
            if sk is None:
                continue
            cases.append((seed, i, shape_name, sk, schedule))

    print(f"Built {len(cases)} cases")
    print(f"Running PG with isolation={args.isolation}")

    obs_list = []
    for (seed, i, shape, sk, schedule) in cases:
        try:
            obs = run_postgres_scheduled(sk, schedule, isolation=args.isolation)
        except Exception as e:
            print(f"seed={seed} i={i} shape={shape} run failed: {e}")
            obs = None
        obs_list.append(obs)

    print("Calling Elle (chunked batch with per-case fallback)...")
    from jepsen_smt.elle_bridge import classify as elle_classify_one
    valid = [(c, o) for c, o in zip(cases, obs_list) if o is not None]
    elle_verdicts = [None] * len(valid)

    def run_chunk(start, end):
        try:
            verds = elle_classify_batch([o for _, o in valid[start:end]], timeout_s=600.0)
            for i, v in enumerate(verds):
                elle_verdicts[start + i] = v
            return True
        except Exception as e:
            print(f"  chunk [{start}:{end}] failed: {str(e)[:200]}")
            return False

    chunk_size = 50
    i = 0
    while i < len(valid):
        end = min(i + chunk_size, len(valid))
        if not run_chunk(i, end):
            # fall back to single-case
            for j in range(i, end):
                try:
                    elle_verdicts[j] = elle_classify_one(valid[j][1], timeout_s=60.0)
                except Exception as e:
                    print(f"    case {j} failed: {str(e)[:150]}")
        i = end

    print("Running E13...")
    e13_verdicts = [e13_classify(o) for _, o in valid]

    # Summarize
    summary = {
        "isolation": args.isolation,
        "seeds": args.seeds,
        "per_seed": args.per_seed,
        "n_cases": len(valid),
        "cp_stronger": 0,
        "rw_stronger": 0,
        "e13_strictly_stronger": 0,
        "e13_eq_cp": 0,
        "e13_lt_cp": 0,
        "cp_unsupported": 0,
        "details_disagreement": [],
    }

    summary["elle_errors"] = 0
    with out_path.open("w") as f:
        for ((seed, i, shape, sk, schedule), obs), elle, e13 in zip(valid, elle_verdicts, e13_verdicts):
            if elle is None:
                summary["elle_errors"] += 1
                continue
            e13_n = normalize(e13.strongest_consistency)
            rw_n = normalize(elle.strongest_consistency)
            cp_supp = elle.closed_predicate_supported
            cp_n = normalize(elle.closed_predicate_strongest) if cp_supp else None

            row = {
                "seed": seed, "i": i, "shape": shape,
                "e13": e13_n, "rw": rw_n, "cp": cp_n,
                "cp_supported": cp_supp,
            }
            f.write(json.dumps(row) + "\n")

            if not cp_supp:
                summary["cp_unsupported"] += 1
            else:
                if RANK[cp_n] > RANK[e13_n]:
                    summary["cp_stronger"] += 1
                    summary["details_disagreement"].append({
                        "seed": seed, "i": i, "shape": shape,
                        "kind": "cp_stronger",
                        "e13": e13_n, "cp": cp_n, "rw": rw_n,
                    })
                elif RANK[e13_n] > RANK[cp_n]:
                    summary["e13_strictly_stronger"] += 1
                else:
                    summary["e13_eq_cp"] += 1

            if RANK[rw_n] > RANK[e13_n]:
                summary["rw_stronger"] += 1
                summary["details_disagreement"].append({
                    "seed": seed, "i": i, "shape": shape,
                    "kind": "rw_stronger",
                    "e13": e13_n, "cp": cp_n, "rw": rw_n,
                })

    print(json.dumps(summary, indent=2))
    return 0 if summary["cp_stronger"] == 0 and summary["rw_stronger"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
