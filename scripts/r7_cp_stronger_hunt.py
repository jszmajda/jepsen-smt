"""Round-7 cp-stronger probe hunt — patterns rounds 1-6 didn't try.

Goal: find an Observation where Elle's closed-predicate verdict is
strictly stronger than E13's (cp says SER, E13 says <SER) and the
disagreement reflects a genuine anomaly cp catches but E13 misses,
NOT just cp's blindness to intra-tx semantics.

Probes:
  Q1: Long anti-dependency cycles (3+ tx, with predicate reads).
  Q2: Predicate-anti-dep at value boundaries.
  Q3: Phantom-write-skew with multiple predicates per tx.
  Q4: G2-cycle via predicate-only reads.
  Q5: Lost-update with predicate semantics.
  Q6: Read-only-anomaly (Fekete/Liarokapis) under SI.
"""
from __future__ import annotations

from jepsen_smt.model import Op, Skeleton, Transaction
from jepsen_smt.harness import Observation
from jepsen_smt.elle_bridge import classify_batch as elle_classify_batch
from jepsen_smt.inference import classify as e13_classify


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


RANK = {"(none)": 0, "rc": 1, "si": 2, "ser": 3}


PROBES = []  # list of (label, sk, obs)


def compare(label, sk, obs):
    PROBES.append((label, sk, obs))


def Q1_3tx_anti_dep_cycle():
    """T0 reads k=0; T1 writes k=0, reads k=1; T2 writes k=1.
    Cycle: T0 reads from T2 (initial), T1 reads from T2 (initial),
    T2 reads from T0?
    Just construct a clean phantom-write-skew."""
    pred = ('eq', 'v', 100)
    sk = Skeleton([
        Transaction(0, [Op.pr(pred), Op.w(0, 200)]),
        Transaction(1, [Op.pr(pred), Op.w(1, 200)]),
    ], n_keys=2)
    # Both txs see no rows matching v=100 (correct for initial), then
    # write disjoint keys. Observed empty pred-read.
    obs = Observation(
        skeleton=sk,
        predicate_reads={(0, 0): [], (1, 0): []},
        aborted={0: False, 1: False},
    )
    compare("Q1 phantom-write-skew (disjoint w, both pred read empty)", sk, obs)


def Q2_pred_anti_dep_value_boundary():
    """T0 reads pred(>100), T1 writes 150; T0 commits before seeing T1."""
    sk = Skeleton([
        Transaction(0, [Op.pr(('gt', 'v', 100))]),
        Transaction(1, [Op.w(0, 150)]),
    ], n_keys=2)
    # T0 sees nothing (T1 hasn't committed).
    obs = Observation(
        skeleton=sk,
        predicate_reads={(0, 0): []},
        aborted={0: False, 1: False},
    )
    compare("Q2 pred(gt v 100), T1 w 150 — T0 misses", sk, obs)


def Q3_multi_predicate_per_tx():
    """T0 has two pred-reads, returns inconsistent results between them."""
    sk = Skeleton([
        Transaction(0, [Op.pr(('eq', 'v', 100)), Op.pr(('eq', 'v', 100))]),
        Transaction(1, [Op.w(0, 100)]),
    ], n_keys=2)
    # T0 first sees nothing, then sees (0, 100) — phantom mid-tx.
    obs = Observation(
        skeleton=sk,
        predicate_reads={(0, 0): [], (0, 1): [(0, 100)]},
        aborted={0: False, 1: False},
    )
    compare("Q3 mid-tx phantom (T0 two preds disagree)", sk, obs)


def Q4_g2_cycle_pred_only():
    """T0 pred-reads (eq v 100), writes (1, 200);
    T1 pred-reads (eq v 200), writes (0, 100);
    Both committed, both see no rows."""
    sk = Skeleton([
        Transaction(0, [Op.pr(('eq', 'v', 100)), Op.w(1, 200)]),
        Transaction(1, [Op.pr(('eq', 'v', 200)), Op.w(0, 100)]),
    ], n_keys=2)
    obs = Observation(
        skeleton=sk,
        predicate_reads={(0, 0): [], (1, 0): []},
        aborted={0: False, 1: False},
    )
    compare("Q4 G2-pred (mutual phantom blindness)", sk, obs)


def Q5_lost_update_pred():
    """T0 reads pred (eq v 100); T1 reads pred (eq v 100); both update k=0.
    Only one commit must succeed under SI. If both commit, lost update."""
    sk = Skeleton([
        Transaction(0, [Op.pr(('eq', 'v', 100)), Op.w(0, 200)]),
        Transaction(1, [Op.pr(('eq', 'v', 100)), Op.w(0, 300)]),
    ], n_keys=2)
    # Both pred-reads return [] (initial v=0); both write same key
    # (different values).
    obs = Observation(
        skeleton=sk,
        predicate_reads={(0, 0): [], (1, 0): []},
        aborted={0: False, 1: False},
    )
    compare("Q5 lost-update on shared key under pred", sk, obs)


def Q6_read_only_anomaly():
    """Three-tx read-only anomaly setup (bank-balance check).
    T0 reads k=0; T1 reads k=0, k=1; T2 writes k=0; concurrent."""
    pred = ('eq', 'v', 0)
    sk = Skeleton([
        Transaction(0, [Op.r(0)]),
        Transaction(1, [Op.r(0), Op.r(1)]),
        Transaction(2, [Op.w(0, 50)]),
    ], n_keys=2)
    # Observation: t0 reads 50 (after T2 commits), t1 reads 0,0
    # (before T2). Then there's an anti-dep: T1 ← T0 ← T2, and T1 < T2
    # by initial state. But T1 commits after T0 sees T2.
    obs = Observation(
        skeleton=sk,
        reads={
            (0, 0): 50,
            (1, 0): 0,
            (1, 1): 0,
        },
        aborted={0: False, 1: False, 2: False},
    )
    compare("Q6 read-only anomaly (bank balance)", sk, obs)


def Q7_g_single_via_pred():
    """T0 pred-reads sees nothing; T1 inserts. T0's read happens before T1
    commits (RR-snapshot). If we observe T0's read AFTER T1 commits in
    real-time but T0 still saw nothing — that's stale-read.
    """
    pred = ('eq', 'v', 100)
    sk = Skeleton([
        Transaction(0, [Op.pr(pred), Op.w(0, 200)]),
        Transaction(1, [Op.insert(2, 100)]),
    ], n_keys=2)
    # T0 commits AFTER T1, but T0 sees nothing matching pred.
    obs = Observation(
        skeleton=sk,
        predicate_reads={(0, 0): []},
        aborted={0: False, 1: False},
        commit_ns={0: 200, 1: 100},
        start_ns={0: 50, 1: 80},
    )
    compare("Q7 stale pred-read after concurrent insert (real-time)", sk, obs)


def main():
    Q1_3tx_anti_dep_cycle()
    Q2_pred_anti_dep_value_boundary()
    Q3_multi_predicate_per_tx()
    Q4_g2_cycle_pred_only()
    Q5_lost_update_pred()
    Q6_read_only_anomaly()
    Q7_g_single_via_pred()

    obs_list = [obs for _, _, obs in PROBES]
    print(f"Running {len(PROBES)} probes batched...")
    elle_verds = elle_classify_batch(obs_list, timeout_s=600.0)
    e13_verds = [e13_classify(o) for o in obs_list]

    for (label, sk, obs), elle_v, e13_v in zip(PROBES, elle_verds, e13_verds):
        e13_n = normalize(e13_v.strongest_consistency)
        rw_n = normalize(elle_v.strongest_consistency)
        cp_n = normalize(elle_v.closed_predicate_strongest) if elle_v.closed_predicate_supported else "(unsupp)"
        cp_supp = elle_v.closed_predicate_supported

        cp_stronger = cp_supp and RANK.get(cp_n, 0) > RANK.get(e13_n, 0)
        rw_stronger = RANK.get(rw_n, 0) > RANK.get(e13_n, 0)
        flag = ""
        if cp_stronger:
            flag += "  ** CP-STRONGER **"
        if rw_stronger:
            flag += "  ** RW-STRONGER **"
        print(f"{label}:")
        print(f"  e13={e13_n}  rw={rw_n}  cp={cp_n}{flag}")
        print(f"  rw anom: {elle_v.anomaly_types}")
        if cp_supp:
            print(f"  cp anom: {elle_v.closed_predicate_anomaly_types}")


if __name__ == "__main__":
    main()
