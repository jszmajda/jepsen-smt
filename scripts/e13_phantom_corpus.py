"""E13 phantom corpus: 30 distinct phantom-driving histories executed
against PG REPEATABLE READ and PG READ COMMITTED, classified by E13
and Elle's two checkers. Tests:

- Does PG-RR genuinely prevent phantoms across our predicate variety?
- Does PG-RC genuinely produce phantoms?
- Do E13 and closed-predicate agree on the corpus when supported?
- How often does E13 surface anomalies that closed-predicate misses?
"""
from __future__ import annotations
import argparse, json, random, subprocess, sys, time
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


def gen_phantom_skeleton(rng: random.Random):
    """Pick a phantom shape: T0 reads a predicate twice; T1 changes the
    universe in a way that affects matching. Returns (skeleton, schedule).
    """
    pred = rng.choice(PREDICATE_VARIANTS)
    n_keys = 3
    target_key = rng.randrange(n_keys)
    write_kind = rng.choice(["insert", "write", "delete"])

    if write_kind == "insert":
        target_key_new = n_keys
        n_keys = n_keys + 1
        t1_op = Op.insert(target_key_new, 100)
    elif write_kind == "write":
        t1_op = Op.w(target_key, 100)
    else:  # delete
        t1_op = Op.delete(target_key)

    sk = Skeleton([
        Transaction(0, [Op.pr(pred), Op.pr(pred)]),
        Transaction(1, [t1_op]),
    ], n_keys=n_keys)

    schedule = [
        ("begin", 0),
        ("op", 0, 0),
        ("begin", 1),
        ("op", 1, 0),
        ("commit", 1),
        ("op", 0, 1),
        ("commit", 0),
    ]
    return sk, schedule, write_kind, pred


def main(n: int, seed: int):
    rng = random.Random(seed)
    print(f"E13 phantom corpus: {n} distinct phantom workloads × PG-RR + PG-RC")

    subprocess.run(
        ["/opt/homebrew/opt/postgresql@16/bin/psql", "-d", "jepsen_smt_redteam",
         "-c", "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
               "WHERE datname='jepsen_smt_redteam' AND pid <> pg_backend_pid()"],
        capture_output=True, check=False)
    time.sleep(0.5)

    rr_obs = []
    rc_obs = []
    metadata = []
    for i in range(n):
        sk, schedule, kind, pred = gen_phantom_skeleton(rng)
        try:
            obs_rr = run_postgres_scheduled(sk, schedule, isolation="REPEATABLE READ")
            obs_rc = run_postgres_scheduled(sk, schedule, isolation="READ COMMITTED")
        except Exception as e:  # noqa: BLE001
            print(f"  case {i}: harness error {e}")
            continue
        rr_obs.append(obs_rr)
        rc_obs.append(obs_rc)
        metadata.append({"i": i, "write_kind": kind, "predicate": list(pred)})

    print(f"  collected {len(rr_obs)} histories; classifying...")
    rr_e13 = [e13_classify(o) for o in rr_obs]
    rc_e13 = [e13_classify(o) for o in rc_obs]
    rr_elle = classify_batch(rr_obs, timeout_s=300.0)
    rc_elle = classify_batch(rc_obs, timeout_s=300.0)

    def normalize(s):
        if s in ("strict-serializable", "serializable"): return "ser"
        if s == "snapshot-isolation": return "si"
        if s == "read-committed": return "rc"
        return s or "(none)"

    print("\n=== PG REPEATABLE READ (SI) — should NOT produce phantoms ===")
    rr_phantoms_e13 = sum(1 for v in rr_e13
                          if v.strongest_consistency == "read-committed")
    rr_phantoms_cp = sum(1 for v in rr_elle
                         if v.closed_predicate_supported
                         and v.closed_predicate_strongest == "read-committed")
    print(f"  E13 says phantom (RC-only):                   {rr_phantoms_e13}/{len(rr_obs)}")
    print(f"  closed-predicate says phantom (RC-only):      {rr_phantoms_cp}/{len(rr_obs)}")

    print("\n=== PG READ COMMITTED — should produce phantoms ===")
    rc_phantoms_e13 = sum(1 for v in rc_e13
                          if v.strongest_consistency == "read-committed")
    rc_phantoms_cp = sum(1 for v in rc_elle
                         if v.closed_predicate_supported
                         and v.closed_predicate_strongest == "read-committed")
    rc_supported_cp = sum(1 for v in rc_elle if v.closed_predicate_supported)
    print(f"  E13 says phantom (RC-only):                   {rc_phantoms_e13}/{len(rc_obs)}")
    print(f"  closed-predicate says phantom (RC-only):      {rc_phantoms_cp}/{rc_supported_cp} supported")

    # Disagreements
    print("\n=== Cases where E13 and closed-predicate disagree (PG-RC) ===")
    for meta, e13_v, elle_v in zip(metadata, rc_e13, rc_elle):
        e13_n = normalize(e13_v.strongest_consistency)
        if not elle_v.closed_predicate_supported:
            continue  # skip unsupported
        cp_n = normalize(elle_v.closed_predicate_strongest)
        if e13_n != cp_n:
            print(f"  case {meta['i']:3d}: write_kind={meta['write_kind']:7s} "
                  f"pred={tuple(meta['predicate'])}  E13={e13_n}  cp={cp_n}")

    out = Path(f"runs/e13/phantom-corpus-{time.strftime('%Y%m%d-%H%M%S')}.jsonl")
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w") as f:
        for meta, obs_rr, obs_rc, e13_rr, e13_rc, elle_rr, elle_rc in zip(
                metadata, rr_obs, rc_obs, rr_e13, rc_e13, rr_elle, rc_elle):
            f.write(json.dumps({
                "meta": meta,
                "rr": {"e13": e13_rr.strongest_consistency,
                       "rw": elle_rr.strongest_consistency,
                       "cp_supported": elle_rr.closed_predicate_supported,
                       "cp": elle_rr.closed_predicate_strongest,
                       "cp_anomalies": elle_rr.closed_predicate_anomaly_types},
                "rc": {"e13": e13_rc.strongest_consistency,
                       "rw": elle_rc.strongest_consistency,
                       "cp_supported": elle_rc.closed_predicate_supported,
                       "cp": elle_rc.closed_predicate_strongest,
                       "cp_anomalies": elle_rc.closed_predicate_anomaly_types},
            }) + "\n")
    print(f"\nrecords: {out}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("-n", type=int, default=30)
    ap.add_argument("--seed", type=int, default=42)
    a = ap.parse_args()
    main(a.n, a.seed)
