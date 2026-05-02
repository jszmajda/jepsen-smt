"""H14 cross-DB port: closed-loop ghost-family narrowing against
SQLite (WAL mode, snapshot isolation for readers).

This is a port of `scripts/h14_aphyr_demo.py` from PostgreSQL REPEATABLE
READ to SQLite WAL. The point of the port is to test whether the H14
narrowing claim depends on PG-RR's specific snapshot semantics, or
whether it generalizes to ANY DB that gives the snapshot-aligned probe
the same view as the target tx's snapshot.

Why SQLite WAL is a fair comparison
-----------------------------------
SQLite in WAL mode provides true snapshot isolation for read
transactions:
  * A deferred BEGIN takes its read snapshot at the FIRST SELECT
    (not at BEGIN), exactly like PG-RR.
  * Concurrent writers commit new versions to the WAL without
    invalidating the reader's snapshot.

The H14 Aphyr workload is read-dominant (T0 is read-only; T1 and T2
are single-write txs that COMMIT before overlapping with each other).
This fits within SQLite WAL's "at most one concurrent writer"
constraint — none of T1, T2 are ever in flight together.

Schedule (identical event-list to the PG-RR demo):
    begin T1; T1.w(1,75); commit T1   — T1 commits BEFORE T0
    begin T0; T0.pr(...)              — T0's snapshot established here
    begin T2; T2.w(2,200); commit T2  — T2 commits DURING T0
    commit T0

Expected behaviour
------------------
The initial GhostFamily extracted from T0's predicate observation
(`pr(range,v,50,100) -> [(1,75)]`) is structurally identical to the
PG-RR case: the encoder doesn't know real-time order, so it admits
serializations where T0 saw (2,200) and serializations where it didn't.
Initial family_size should be 3 (matching PG); free positions = 1
(key 2 under T0's snapshot, candidates {0, 200}).

After the snapshot-aligned probe runs against SQLite WAL and returns
v=0 for key 2 (because the probe's snapshot — taken at the same
real-time instant as T0's — also predates T2's commit), the
retroactive-prepend merge should narrow the family to family_size=1,
n_free=0, H=0 — same as PG-RR.

If this works it generalizes the H14 claim. If it doesn't, that
exposes a PG-RR-specific assumption.

Run:
    PYTHONPATH=src python scripts/h14_sqlite_demo.py
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from jepsen_smt.experiment_guider import (
    Probe,
    attach_probe_to_skeleton,
    estimate_h_before,
    propose_probes,
)
from jepsen_smt.ghost_family import (
    ABSENT,
    GhostFamily,
    _modify_observation_with_ghost_pin,
    extract_ghost_family,
)
from jepsen_smt.harness import Observation, run_sqlite_scheduled
from jepsen_smt.model import Op, OpKind, Skeleton, Transaction


DB_PATH = "/tmp/jepsen_smt_h14_sqlite.db"
ISOLATION = "WAL-SI"  # informational; SQLite WAL gives readers SI
MAX_ITER = 5
VALUE_SPACE = {0, 25, 50, 75, 100, 200, None}


# ---------- Helpers (mirror the PG demo, no PG-specific concerns) ----------


def banner(s: str) -> None:
    print()
    print("=" * 72)
    print(s)
    print("=" * 72)


# SQLite has no equivalent of "stale backends pinning locks across runs"
# because we recreate the DB file at the start of every run_sqlite_scheduled
# call. So we skip kill_idle_pg_backends entirely.


# ---------- Aphyr-equivalent setup (identical event list to PG demo) ----------


def build_aphyr_equivalent_setup() -> tuple[Skeleton, list, str]:
    """Same skeleton + schedule as the PG-RR demo. The schedule is
    identical at the event level; only the SUT it runs against changes.
    """
    sk = Skeleton([
        Transaction(0, [Op.pr(("range", "v", 50, 100))]),
        Transaction(1, [Op.w(1, 75)]),
        Transaction(2, [Op.w(2, 200)]),
    ], n_keys=3)

    schedule = [
        ("begin", 1),
        ("op", 1, 0),
        ("commit", 1),
        ("begin", 0),
        ("op", 0, 0),
        ("begin", 2),
        ("op", 2, 0),
        ("commit", 2),
        ("commit", 0),
    ]
    desc = (
        "Aphyr-equivalent (SQLite WAL SI-ambiguous): "
        "T0:pr(range,v,50,100); T1:w(1,75); T2:w(2,200). "
        "T1 commits BEFORE T0; T2 commits DURING T0."
    )
    return sk, schedule, desc


# ---------- Snapshot-aligned probe scheduling ----------


def attach_probe_with_snapshot_alignment(
    obs: Observation,
    probe: Probe,
    original_schedule: list,
) -> tuple[Skeleton, list]:
    """Insert the probe immediately after the snap-tid's first op so the
    probe's first SELECT executes BEFORE any later writers commit.

    Identical to the PG-RR helper because SQLite WAL takes the read
    snapshot at the same point in the schedule (first read), not at
    BEGIN. Lifted unchanged from h14_aphyr_demo.py.
    """
    new_sk, _ = attach_probe_to_skeleton(obs, probe)
    probe_tid = obs.skeleton.n_txns
    if not probe.targets:
        return new_sk, list(probe.schedule_events)

    snap_tid = probe.targets[0][0]

    new_schedule: list = []
    inserted = False
    snap_first_op_seen = False
    n_probe_ops = len(probe.probe_tx_ops)

    for ev in original_schedule:
        kind = ev[0]
        ev_tid = ev[1]
        new_schedule.append(ev)

        if (kind == "op" and ev_tid == snap_tid
                and not snap_first_op_seen):
            snap_first_op_seen = True
            if not inserted:
                new_schedule.append(("begin", probe_tid))
                for j in range(n_probe_ops):
                    new_schedule.append(("op", probe_tid, j))
                inserted = True

    if not inserted:
        new_schedule = (
            [("begin", probe_tid)]
            + [("op", probe_tid, j) for j in range(n_probe_ops)]
            + new_schedule
        )

    new_schedule.append(("commit", probe_tid))
    return new_sk, new_schedule


# ---------- Probe-result extraction ----------


def extract_probe_value(probe_obs: Observation, probe: Probe,
                        target_pos: tuple[int, int]) -> object:
    probe_tid = probe_obs.skeleton.n_txns - 1
    snap_tid, target_k = target_pos

    if probe.probe_kind in ("point-pin", "unresolved-point-pin"):
        v = probe_obs.reads.get((probe_tid, 0), ABSENT)
        return v
    elif probe.probe_kind == "predicate-split":
        rows = probe_obs.predicate_reads.get((probe_tid, 0), [])
        for (k, v) in rows:
            if k == target_k:
                return v
        return ABSENT
    else:
        raise ValueError(f"unknown probe_kind: {probe.probe_kind}")


# ---------- Reporting ----------


def print_observation_summary(obs: Observation, label: str = "") -> None:
    if label:
        print(f"\n[{label}] Observation summary (sut={obs.sut}):")
    else:
        print(f"\nObservation summary (sut={obs.sut}):")
    if obs.error:
        print(f"  error: {obs.error}")
    print(f"  reads: {dict(obs.reads)}")
    print(f"  predicate_reads: {dict(obs.predicate_reads)}")
    print(f"  aborted: {dict(obs.aborted)}")
    print(f"  final_state: {dict(obs.final_state)}")


def print_probe(p: Probe, idx: int) -> None:
    print(f"  #{idx} kind={p.probe_kind} "
          f"gain={p.expected_info_gain:.3f} bits  targets={p.targets}")
    print(f"     probe_tx_ops: {p.probe_tx_ops}")
    print(f"     {p.explanation}")


def print_family(family: GhostFamily, label: str = "") -> None:
    if label:
        print(f"\n[{label}] {family.summarize()}")
    else:
        print(f"\n{family.summarize()}")


# ---------- Closed loop ----------


def run_h14_loop() -> dict:
    banner("H14 cross-DB port: closed-loop ghost-family narrowing on SQLite WAL")

    initial_skeleton, initial_schedule, desc = build_aphyr_equivalent_setup()
    print(f"\nSetup: {desc}")
    print(f"Isolation: {ISOLATION} (SQLite WAL provides SI for readers)")
    print(f"Initial skeleton has {initial_skeleton.n_txns} transactions, "
          f"{initial_skeleton.n_keys} initial keys.")
    print(f"Initial schedule has {len(initial_schedule)} events:")
    for ev in initial_schedule:
        print(f"  {ev}")

    banner("Step 1: run initial schedule against SQLite WAL")
    initial_obs = run_sqlite_scheduled(
        initial_skeleton, initial_schedule, db_path=DB_PATH,
        isolation=ISOLATION,
    )
    print_observation_summary(initial_obs, label="initial")

    family_history: list[dict] = []
    obs = initial_obs
    iter_n = 0
    convergence_reason = "unknown"
    last_snap: dict | None = None

    while iter_n < MAX_ITER:
        banner(f"Iteration {iter_n}")
        family = extract_ghost_family(obs, value_space=VALUE_SPACE)
        snap = {
            "iter": iter_n,
            "n_forced": len(family.forced_versions),
            "n_free": family.n_free(),
            "n_unresolved": len(family.unresolved_versions),
            "report_level": family.report_level,
            "consistent_with": dict(family.consistent_with),
            "h_before": estimate_h_before(family),
            "family_size": family.family_size,
        }
        family_history.append(snap)
        print_family(family, label=f"iter {iter_n}")
        print(f"H_before estimate: {snap['h_before']:.3f} bits  "
              f"family_size={snap['family_size']}")

        if family.is_resolved():
            print("\n>>> Family fully resolved: no free, no unresolved positions.")
            convergence_reason = "resolved"
            break

        if last_snap is not None and (
            snap["n_free"] == last_snap["n_free"]
            and snap["n_forced"] == last_snap["n_forced"]
            and snap["n_unresolved"] == last_snap["n_unresolved"]
            and abs(snap["h_before"] - last_snap["h_before"]) < 1e-9
        ):
            print("\n>>> No progress since last iteration; stopping.")
            convergence_reason = "no_progress"
            break
        last_snap = snap

        probes = propose_probes(family, obs, k=3)
        if not probes:
            print("\n>>> propose_probes returned no probes; stopping.")
            convergence_reason = "no_probes"
            break

        print(f"\nTop {len(probes)} probes (ranked):")
        for i, p in enumerate(probes, 1):
            print_probe(p, i)
        chosen = probes[0]
        target_pos = chosen.targets[0]
        print(f"\nChosen: probe #{1} ({chosen.probe_kind}, "
              f"target={chosen.targets}, op={chosen.probe_tx_ops})")

        new_sk, new_sched = attach_probe_with_snapshot_alignment(
            initial_obs, chosen, initial_schedule,
        )
        print(f"\nSnapshot-aligned schedule "
              f"({len(new_sched)} events, probe_tid={initial_skeleton.n_txns}):")
        for ev in new_sched:
            print(f"  {ev}")

        banner(f"Step {iter_n + 2}: execute snapshot-aligned schedule on SQLite WAL")
        try:
            probe_obs = run_sqlite_scheduled(
                new_sk, new_sched, db_path=DB_PATH, isolation=ISOLATION,
            )
        except Exception as e:  # noqa: BLE001
            print(f"SQLite harness error: {e}")
            convergence_reason = f"sqlite_error: {e}"
            break
        print_observation_summary(probe_obs, label=f"iter {iter_n} probe run")

        observed_value = extract_probe_value(probe_obs, chosen, target_pos)
        v_pretty = "ABSENT" if observed_value is ABSENT else repr(observed_value)
        print(f"\nProbe observation at {target_pos}: {v_pretty}")

        snap_tid, target_k = target_pos
        merged_obs = _modify_observation_with_ghost_pin(
            obs,
            snapshot_tid=snap_tid,
            op_idx=0,
            key=target_k,
            candidate=observed_value,
        )
        print(f"\nMerge: retroactively prepend r(k={target_k})={v_pretty} "
              f"into T{snap_tid}.")
        obs = merged_obs
        iter_n += 1
    else:
        convergence_reason = "max_iter"

    banner("Final state")
    final_family = extract_ghost_family(obs, value_space=VALUE_SPACE)
    print_family(final_family, label="final")
    final_snap = {
        "iter": iter_n,
        "n_forced": len(final_family.forced_versions),
        "n_free": final_family.n_free(),
        "n_unresolved": len(final_family.unresolved_versions),
        "report_level": final_family.report_level,
        "consistent_with": dict(final_family.consistent_with),
        "h_before": estimate_h_before(final_family),
        "family_size": final_family.family_size,
    }
    if not family_history or family_history[-1]["iter"] != iter_n:
        family_history.append(final_snap)
    print(f"H_after estimate: {final_snap['h_before']:.3f} bits  "
          f"family_size={final_snap['family_size']}")
    print(f"convergence_reason: {convergence_reason}")
    print(f"iterations executed: {iter_n}")

    return {
        "convergence_reason": convergence_reason,
        "iterations": iter_n,
        "family_history": family_history,
    }


# ---------- Trace + summary ----------


def print_trace(trace: dict) -> None:
    banner("Trace summary")
    fh = trace["family_history"]
    print(f"convergence_reason: {trace['convergence_reason']}")
    print(f"iterations: {trace['iterations']}")
    print("\nfamily history (one row per iter):")
    print(f"{'iter':>4}  {'forced':>6}  {'free':>4}  {'unresolved':>10}  "
          f"{'fam_sz':>6}  {'H_bits':>7}  report_level")
    for snap in fh:
        rl = snap.get("report_level") or "-"
        fs = snap.get("family_size")
        fs_str = "-" if fs is None else str(fs)
        print(f"{snap['iter']:>4}  {snap['n_forced']:>6}  "
              f"{snap['n_free']:>4}  {snap['n_unresolved']:>10}  "
              f"{fs_str:>6}  {snap['h_before']:>7.3f}  {rl}")
    if len(fh) >= 2:
        delta = fh[0]["h_before"] - fh[-1]["h_before"]
        sign = "+" if delta >= 0 else "-"
        print(f"\nH_before(initial) - H_before(final) = "
              f"{sign}{abs(delta):.3f} bits")
        free_delta = fh[0]["n_free"] - fh[-1]["n_free"]
        print(f"free positions: {fh[0]['n_free']} -> {fh[-1]['n_free']} "
              f"(delta {free_delta:+d})")


def print_summary(trace: dict) -> None:
    banner("H14 SQLite demo summary")
    fh = trace["family_history"]
    initial = fh[0]
    final = fh[-1]
    converged = trace["convergence_reason"] == "resolved"
    fs_init = initial.get("family_size")
    fs_final = final.get("family_size")
    print(f"""
Closed-loop ghost-family narrowing on SQLite (WAL, SI for readers) —
H14 cross-DB port.

Setup: Aphyr-equivalent (SQLite WAL SI-ambiguous).

Initial GhostFamily:
  forced positions: {initial["n_forced"]}
  free positions:   {initial["n_free"]}
  unresolved:       {initial["n_unresolved"]}
  family_size:      {fs_init}
  H_before:         {initial["h_before"]:.3f} bits

Final GhostFamily (after {trace["iterations"]} probe iteration(s)):
  forced positions: {final["n_forced"]}
  free positions:   {final["n_free"]}
  unresolved:       {final["n_unresolved"]}
  family_size:      {fs_final}
  H_after:          {final["h_before"]:.3f} bits
  convergence_reason: {trace["convergence_reason"]}

End-to-end status: {"DEMONSTRATED" if converged else "PARTIAL DEMONSTRATION"}.
  Family narrowing on SQLite WAL: H {initial["h_before"]:.3f} -> {final["h_before"]:.3f} bits, """
          f"""free {initial["n_free"]} -> {final["n_free"]}, """
          f"""family_size {fs_init} -> {fs_final}.
""")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true",
                        help="Skip SQLite execution; print setup only.")
    args = parser.parse_args()

    if args.dry_run:
        sk, sched, desc = build_aphyr_equivalent_setup()
        print(f"Setup: {desc}")
        print(f"Skeleton: {sk}")
        print(f"Schedule events ({len(sched)}):")
        for ev in sched:
            print(f"  {ev}")
        return

    trace = run_h14_loop()
    print_trace(trace)
    print_summary(trace)
    banner("End of H14 SQLite demo")


if __name__ == "__main__":
    main()
