"""E13 diverse corpus: phantom workloads spanning multiple structural
shapes, run against PG-RR/PG-RC and classified by E13 + Elle's two
checkers. Goal: surface every kind of disagreement between E13 and
closed-predicate, not just the canonical 2-tx phantom shape.

Shapes covered:
  S1: 2-tx phantom (T0 reads, T1 writes/inserts/deletes, T0 reads again)
  S2: 3-tx multi-reader phantom (T0/T2 read, T1 writes, all see change)
  S3: 2-tx mixed point+predicate (T0 point-reads then pred-reads,
       T1 changes the universe)
  S4: 3-tx INSERT + DELETE chain (T0 reads, T1 INSERTs, T2 DELETEs,
       T0 reads again)
  S5: T0 writes own value then pred-reads (RYOW under predicate)
  S6: aborted-T1 (T1 writes/inserts then rolls back; T0 reads twice)
  S7: 2-tx WRITE-of-matching-value (force value-phantom under :all)
  S8: 2-tx DELETE-of-matching-value (force membership phantom)

Each shape × predicate × isolation level produces one observation.
Each observation classified by all three checkers and tabulated.
"""
from __future__ import annotations
import argparse, itertools, json, random, subprocess, sys, time
from collections import Counter
from pathlib import Path

from jepsen_smt.model import Op, Skeleton, Transaction
from jepsen_smt.harness import run_postgres_scheduled
from jepsen_smt.elle_bridge import classify_batch
from jepsen_smt.inference import classify as e13_classify


PREDICATE_VARIANTS = [
    ('eq', 'v', 100),
    ('neq', 'v', 0),
    ('gt', 'v', 50),
    ('lt', 'v', 200),
    ('range', 'v', 50, 200),
    ('all',),
]


def shape_S1(rng, pred, write_kind=None):
    """T0 reads pred twice; T1 changes a key matching the predicate."""
    n_keys = 2
    if write_kind is None:
        write_kind = rng.choice(["insert", "write", "delete"])
    # Choose a key whose initial-state-vs-after-write actually shifts
    # what the predicate matches.
    if write_kind == "insert":
        target = n_keys
        n_keys += 1
        new_value = 100  # likely matches eq/100, gt/50, lt/200, range, all, neq/0
        t1_op = Op.insert(target, new_value)
    elif write_kind == "write":
        target = 0
        new_value = 100
        t1_op = Op.w(target, new_value)
    else:
        target = 0
        t1_op = Op.delete(target)
    sk = Skeleton([
        Transaction(0, [Op.pr(pred), Op.pr(pred)]),
        Transaction(1, [t1_op]),
    ], n_keys=n_keys)
    schedule = [
        ("begin", 0), ("op", 0, 0),
        ("begin", 1), ("op", 1, 0), ("commit", 1),
        ("op", 0, 1), ("commit", 0),
    ]
    return sk, schedule, write_kind


def shape_S2(rng, pred):
    """T0 reads pred; T1 changes the universe; T2 reads pred too."""
    n_keys = 2
    write_kind = rng.choice(["insert", "write", "delete"])
    if write_kind == "insert":
        target = n_keys
        n_keys += 1
        t1_op = Op.insert(target, 100)
    elif write_kind == "write":
        t1_op = Op.w(0, 100)
    else:
        t1_op = Op.delete(0)
    sk = Skeleton([
        Transaction(0, [Op.pr(pred)]),
        Transaction(1, [t1_op]),
        Transaction(2, [Op.pr(pred)]),
    ], n_keys=n_keys)
    schedule = [
        ("begin", 0), ("op", 0, 0), ("commit", 0),
        ("begin", 1), ("op", 1, 0), ("commit", 1),
        ("begin", 2), ("op", 2, 0), ("commit", 2),
    ]
    return sk, schedule, write_kind


def shape_S3(rng, pred):
    """T0 point-reads, T0 pred-reads; T1 writes."""
    n_keys = 2
    t1_op = Op.w(0, 100)
    sk = Skeleton([
        Transaction(0, [Op.r(0), Op.pr(pred)]),
        Transaction(1, [t1_op]),
    ], n_keys=n_keys)
    schedule = [
        ("begin", 0), ("op", 0, 0),
        ("begin", 1), ("op", 1, 0), ("commit", 1),
        ("op", 0, 1), ("commit", 0),
    ]
    return sk, schedule, "write"


def shape_S4(rng, pred):
    """T0 reads twice; T1 INSERTs, T2 DELETEs (or vice versa)."""
    n_keys = 2
    target = n_keys
    n_keys += 1
    sk = Skeleton([
        Transaction(0, [Op.pr(pred), Op.pr(pred)]),
        Transaction(1, [Op.insert(target, 100)]),
        Transaction(2, [Op.delete(target)]),
    ], n_keys=n_keys)
    schedule = [
        ("begin", 0), ("op", 0, 0),
        ("begin", 1), ("op", 1, 0), ("commit", 1),
        ("begin", 2), ("op", 2, 0), ("commit", 2),
        ("op", 0, 1), ("commit", 0),
    ]
    return sk, schedule, "insert+delete"


def shape_S5(rng, pred):
    """T0 writes own (RYOW), then pred-reads. T1 may also change."""
    n_keys = 2
    sk = Skeleton([
        Transaction(0, [Op.w(0, 100), Op.pr(pred)]),
        Transaction(1, [Op.w(1, 100)]),
    ], n_keys=n_keys)
    schedule = [
        ("begin", 0), ("op", 0, 0),
        ("begin", 1), ("op", 1, 0), ("commit", 1),
        ("op", 0, 1), ("commit", 0),
    ]
    return sk, schedule, "ryow"


def shape_S6(rng, pred):
    """T1 writes then aborts; T0 reads pred twice (no real change)."""
    n_keys = 2
    sk = Skeleton([
        Transaction(0, [Op.pr(pred), Op.pr(pred)]),
        Transaction(1, [Op.w(0, 100)]),
    ], n_keys=n_keys)
    schedule = [
        ("begin", 0), ("op", 0, 0),
        ("begin", 1), ("op", 1, 0), ("rollback", 1),
        ("op", 0, 1), ("commit", 0),
    ]
    return sk, schedule, "aborted_writer"


def shape_S7(rng, pred):
    """Force value-phantom: T1 writes a value matching predicate;
    T0 reads pred twice — under `:all`/`neq,v,0` semantics this exposes
    the value-vs-membership phantom gap; under stricter predicates,
    the value-change just becomes a normal phantom."""
    sk = Skeleton([
        Transaction(0, [Op.pr(pred), Op.pr(pred)]),
        Transaction(1, [Op.w(0, 100)]),
    ], n_keys=2)
    schedule = [
        ("begin", 0), ("op", 0, 0),
        ("begin", 1), ("op", 1, 0), ("commit", 1),
        ("op", 0, 1), ("commit", 0),
    ]
    return sk, schedule, "value_phantom_all"


def shape_S8(rng, pred):
    """Membership phantom via DELETE: pre-populate, then delete."""
    sk = Skeleton([
        Transaction(0, [Op.pr(pred), Op.pr(pred)]),
        Transaction(1, [Op.delete(0)]),
    ], n_keys=2)
    schedule = [
        ("begin", 0), ("op", 0, 0),
        ("begin", 1), ("op", 1, 0), ("commit", 1),
        ("op", 0, 1), ("commit", 0),
    ]
    return sk, schedule, "delete_phantom"


SHAPES = {
    "S1": shape_S1,
    "S2": shape_S2,
    "S3": shape_S3,
    "S4": shape_S4,
    "S5": shape_S5,
    "S6": shape_S6,
    "S7": shape_S7,
    "S8": shape_S8,
}


def main(seed: int):
    rng = random.Random(seed)
    print(f"E13 diverse corpus: {len(SHAPES)} shapes × {len(PREDICATE_VARIANTS)} predicates "
          f"× 2 isolation levels")

    subprocess.run(
        ["/opt/homebrew/opt/postgresql@16/bin/psql", "-d", "jepsen_smt_redteam",
         "-c", "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
               "WHERE datname='jepsen_smt_redteam' AND pid <> pg_backend_pid()"],
        capture_output=True, check=False)
    time.sleep(0.3)

    # Enumerate S1's write_kinds deterministically — avoids RNG-driven
    # collisions with S7 across seeds (per RED_TEAM_E13_DIVERSE_CORPUS rec 2).
    cases = []
    for shape_name, shape_fn in SHAPES.items():
        for pred in PREDICATE_VARIANTS:
            sub_cases = []
            if shape_name == "S1":
                for wk in ("insert", "write", "delete"):
                    sk, schedule, kind = shape_fn(rng, pred, write_kind=wk)
                    sub_cases.append((sk, schedule, kind))
            else:
                sk, schedule, kind = shape_fn(rng, pred)
                sub_cases.append((sk, schedule, kind))
            for sk, schedule, kind in sub_cases:
                for iso in ("REPEATABLE READ", "READ COMMITTED"):
                    try:
                        obs = run_postgres_scheduled(sk, schedule, isolation=iso)
                    except Exception as e:  # noqa: BLE001
                        print(f"  {shape_name} {pred} {iso}: harness error {e}")
                        continue
                    cases.append({
                        "shape": shape_name, "predicate": list(pred),
                        "kind": kind, "iso": iso, "obs": obs,
                    })
    print(f"  collected {len(cases)} histories; classifying...")

    e13_verdicts = [e13_classify(c["obs"]) for c in cases]
    elle_verdicts = classify_batch([c["obs"] for c in cases], timeout_s=300.0)

    def normalize(s):
        if s == "strict-serializable": return "s-ser"
        if s == "serializable": return "ser"
        if s == "snapshot-isolation": return "si"
        if s == "read-committed": return "rc"
        return s or "(none)"

    matrix_rr = Counter()
    matrix_rc = Counter()
    disagreements = []
    for c, e13, elle in zip(cases, e13_verdicts, elle_verdicts):
        e13_n = normalize(e13.strongest_consistency)
        cp_n = ("unsupp" if not elle.closed_predicate_supported
                else normalize(elle.closed_predicate_strongest))
        rw_n = normalize(elle.strongest_consistency)
        bucket = (matrix_rr if c["iso"] == "REPEATABLE READ" else matrix_rc)
        bucket[(e13_n, cp_n, rw_n)] += 1
        if cp_n != "unsupp" and e13_n != cp_n:
            disagreements.append({
                "shape": c["shape"], "predicate": c["predicate"],
                "kind": c["kind"], "iso": c["iso"],
                "e13": e13.strongest_consistency,
                "cp": elle.closed_predicate_strongest,
                "cp_anomalies": elle.closed_predicate_anomaly_types,
                "rw": elle.strongest_consistency,
            })

    print("\n=== PG REPEATABLE READ matrix (E13, cp, rw-reg) -> count ===")
    for k, n in sorted(matrix_rr.items(), key=lambda x: -x[1]):
        print(f"  E13={k[0]:7s}  cp={k[1]:7s}  rw={k[2]:7s}  count={n}")

    print("\n=== PG READ COMMITTED matrix ===")
    for k, n in sorted(matrix_rc.items(), key=lambda x: -x[1]):
        print(f"  E13={k[0]:7s}  cp={k[1]:7s}  rw={k[2]:7s}  count={n}")

    print(f"\n=== E13 vs cp disagreements: {len(disagreements)} ===")
    for d in disagreements:
        iso_short = "RR" if d["iso"] == "REPEATABLE READ" else "RC"
        print(f"  shape={d['shape']:3s} pred={tuple(d['predicate'])!s:30s} "
              f"kind={d['kind']:18s} iso={iso_short:2s}  "
              f"E13={normalize(d['e13']):6s}  cp={normalize(d['cp']):6s}  "
              f"cp_anomalies={d['cp_anomalies']}")

    out = Path(f"runs/e13/diverse-corpus-{time.strftime('%Y%m%d-%H%M%S')}.jsonl")
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w") as f:
        for c, e13, elle in zip(cases, e13_verdicts, elle_verdicts):
            f.write(json.dumps({
                "shape": c["shape"], "predicate": c["predicate"],
                "kind": c["kind"], "iso": c["iso"],
                "e13": e13.strongest_consistency,
                "rw": elle.strongest_consistency,
                "cp_supported": elle.closed_predicate_supported,
                "cp": elle.closed_predicate_strongest,
                "cp_anomalies": elle.closed_predicate_anomaly_types,
            }) + "\n")
    print(f"\nrecords: {out}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=42)
    a = ap.parse_args()
    main(a.seed)
