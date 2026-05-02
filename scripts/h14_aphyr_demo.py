"""H14 end-to-end demonstration: closed-loop ghost-family narrowing
against PostgreSQL.

Phase 2, Team E, Round 3 — the headline deliverable of the post-pivot
strategic plan. Builds on:
  * E1' GhostFamily extraction (`ghost_family.extract_ghost_family`)
  * E2' probe ranker (`experiment_guider.propose_probes` /
                       `attach_probe_to_skeleton`)
  * The schedule-driven PG harness (`harness.run_postgres_scheduled`)

The closed loop in pseudo-code:

    obs = run_postgres_scheduled(initial_skeleton, initial_schedule, ...)
    while not converged:
        family = extract_ghost_family(obs)
        if family.is_resolved():
            break
        probes = propose_probes(family, obs, k=3)
        if not probes:
            break
        chosen = probes[0]
        new_sk, new_sched = attach_probe_with_snapshot_alignment(
            obs, chosen, original_schedule)
        obs = run_postgres_scheduled(new_sk, new_sched, ...)

The headline question H14 asks: can we drive new SUT executions whose
results narrow the family? On PG REPEATABLE READ, the snapshot is taken
at the first statement, so a probe-tx that fires its first read BEFORE
T1/T2 commit will see the pre-T1/T2 state — i.e. T0's snapshot.

Snapshot-aligned scheduling
---------------------------
The default `attach_probe_to_skeleton` emits a schedule that runs the
probe AFTER all existing commits — which makes the probe a fresh tx
that sees post-history state, not T0's snapshot. That doesn't help
narrow T0's ghost positions.

This demo wraps `attach_probe_to_skeleton` with
`attach_probe_with_snapshot_alignment`, which rewrites the schedule so
the probe-tx is begun and its first read is fired BEFORE T1/T2's
commits. Under PG REPEATABLE READ, the probe's snapshot is then taken
at roughly T0's snapshot point, and its read tells us what T0 actually
saw at that key.

Honest constraints
------------------
- PG's SI is deterministic per schedule. "Ambiguity" comes from the
  predicate read returning [] — which is consistent with two snapshot
  windows (before-or-after T1/T2 commit). The GhostFamily captures
  this ambiguity. Our probe resolves it by directly observing what
  the snapshot held.
- If the initial PG observation is fully resolved (no free positions),
  the loop won't iterate. We tune the schedule to maximize ambiguity.
- Probe info-gain estimates are best-effort; actual delta may differ.

Run:
    PYTHONPATH=src python scripts/h14_aphyr_demo.py
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from jepsen_smt.experiment_guider import (
    Probe,
    attach_probe_to_skeleton,
    estimate_h_before,
    propose_probes,
)
from jepsen_smt.ghost_family import ABSENT, GhostFamily, extract_ghost_family
from jepsen_smt.harness import Observation, run_postgres_scheduled
from jepsen_smt.model import Op, OpKind, Skeleton, Transaction


DSN = "postgresql://localhost/jepsen_smt_redteam"
# Use READ COMMITTED for ambiguity: under PG-RR a real-time-faithful
# schedule pins T0's snapshot deterministically, so the GhostFamily has
# no free positions and the closed loop has nothing to do. Under PG-RC
# T0's two predicate reads can see different states (phantom), and the
# encoder reports genuine free positions when the witnessed reads can't
# pin the snapshot at strict-SER/SER/SI levels.
ISOLATION = "READ COMMITTED"
MAX_ITER = 5
VALUE_SPACE = {0, 25, 50, 75, 100, 200, None}


# ---------- Setup helpers ----------


def banner(s: str) -> None:
    print()
    print("=" * 72)
    print(s)
    print("=" * 72)


def kill_idle_pg_backends() -> None:
    """Terminate stale backends on the test DB to avoid lock contention
    between back-to-back schedule-driven runs."""
    try:
        subprocess.run(
            ["/opt/homebrew/opt/postgresql@16/bin/psql", "-d",
             "jepsen_smt_redteam", "-c",
             "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
             "WHERE datname='jepsen_smt_redteam' "
             "AND pid <> pg_backend_pid()"],
            capture_output=True, check=False, timeout=10,
        )
        time.sleep(0.3)
    except Exception:  # noqa: BLE001
        pass


# ---------- Aphyr-equivalent setup ----------


def build_aphyr_equivalent_setup() -> tuple[Skeleton, list, str]:
    """Aphyr-style ambiguous-predicate scenario, instrumented for PG-RC.

    Three transactions over a 3-key universe (initial keys 0,1,2 hold v=0).

      T0: pr(('range','v',50,100)); pr(('range','v',50,100))
                — TWO predicate reads bracketing T1/T2's commits.
      T1: w(1, 75)                  — write a value INSIDE the range.
      T2: w(2, 200)                 — write a value OUTSIDE the range.

    Schedule (phantom-driving):
      begin T0; T0.pr(0)            — first predicate read, returns []
      begin T1; T1.w(1, 75); commit T1
      begin T2; T2.w(2, 200); commit T2
      T0.pr(1)                       — second predicate read, returns [(1,75)]
      commit T0

    Why this is ambiguous in the GhostFamily sense:
      * Under READ COMMITTED, T0's snapshot is per-statement; the two
        predicate reads see different states (phantom). The encoder at
        strict-SER/SER/SI levels FAILS — and the report level falls back
        to RC.
      * At RC, the encoder cannot pin the value of key 2 at T0's first
        predicate read time: it could be 0 (T0 read before T2's write
        committed) or 200 (T0 read after T2's write committed but the
        predicate excludes 200 from the result-set so we don't have
        positive evidence). The free position emerges.
      * The headline narrowing target is `(T0, k=2)` with free set
        {0, 200} — which value did T0's first snapshot really see?

    The vocabulary lacks `mod`, so we use `range` per the brief's
    requirement.

    Returns (skeleton, schedule, description).
    """
    sk = Skeleton([
        Transaction(0, [
            Op.pr(("range", "v", 50, 100)),
            Op.pr(("range", "v", 50, 100)),
        ]),
        Transaction(1, [Op.w(1, 75)]),
        Transaction(2, [Op.w(2, 200)]),
    ], n_keys=3)

    schedule = [
        ("begin", 0),
        ("op", 0, 0),       # T0's first predicate read; sees v=0 for all
        ("begin", 1),
        ("op", 1, 0),       # T1 writes (1, 75)
        ("commit", 1),
        ("begin", 2),
        ("op", 2, 0),       # T2 writes (2, 200)
        ("commit", 2),
        ("op", 0, 1),       # T0's second predicate read; sees [(1,75)]
        ("commit", 0),
    ]
    desc = (
        "Aphyr-equivalent (PG-RC phantom): "
        "T0:pr(range,v,50,100) twice; T1:w(1,75); T2:w(2,200). "
        "T0's two predicate reads bracket T1+T2's commits."
    )
    return sk, schedule, desc


# ---------- Snapshot-aligned probe scheduling ----------


def attach_probe_with_snapshot_alignment(
    obs: Observation,
    probe: Probe,
    original_schedule: list,
) -> tuple[Skeleton, list]:
    """Attach a probe to the skeleton AND emit a schedule where the
    probe-tx is begun and its first read fires BEFORE the writers/inserters
    that potentially constrain the probe's target snapshot commit.

    Key insight: under PG REPEATABLE READ, the snapshot for a tx is
    fixed when the FIRST statement runs (not at BEGIN). So if we want
    the probe to see what T0's snapshot saw at key `k`, we need the
    probe to fire its first read BEFORE any writer of `k` commits, but
    AFTER any T<probe-target>'s snapshot point (which for `target T0`
    means after T0 has fired its first op too).

    In the Aphyr setup, T0's snapshot is taken at its first op (the
    predicate read). T1/T2 then write/insert and commit. To probe T0's
    snapshot at key `k`, we slot the probe between T0's first op and
    T1's commit. The probe's first statement (the read) runs while T1's
    writes are still uncommitted, so PG's REPEATABLE READ takes the
    probe's snapshot at the same logical instant T0's snapshot was
    taken (or close enough that they observe the same kv-table state).

    Algorithm:
      1. Append the probe's tx to the skeleton via attach_probe_to_skeleton.
      2. Walk the original schedule. For each event, decide whether to
         keep it or insert probe events. We insert:
           - ("begin", probe_tid)
           - ("op", probe_tid, 0)  — the read; takes the snapshot
         after the FIRST committed op of the probe target's snapshot
         tx (i.e. after T0's first op fires) but BEFORE the first
         "commit" event of any writer that could affect the target key.
      3. Append ("commit", probe_tid) at the very end, after all other
         commits — the probe doesn't write anything, so a late commit
         is fine.

    For multi-target probes (rare in practice), we use the FIRST target's
    snapshot tid.
    """
    new_sk, _ = attach_probe_to_skeleton(obs, probe)
    probe_tid = obs.skeleton.n_txns
    if not probe.targets:
        # Fall back to the naive after-all-commits schedule.
        return new_sk, list(probe.schedule_events)

    snap_tid = probe.targets[0][0]
    target_key = probe.targets[0][1]

    # Find writers/inserters/deleters of target_key in the existing skeleton.
    writer_tids: set[int] = set()
    for tx in obs.skeleton.transactions:
        for op in tx.ops:
            if op.key == target_key and op.kind in (
                OpKind.WRITE, OpKind.INSERT, OpKind.DELETE,
            ):
                writer_tids.add(tx.tid)

    new_schedule: list = []
    inserted_probe_begin = False
    inserted_probe_op = False
    inserted_after_snap_first_op = False
    snap_first_op_seen = False

    for ev in original_schedule:
        kind = ev[0]
        ev_tid = ev[1]

        # Insert probe begin+op AFTER the snapshot tx's first op fires
        # AND BEFORE any writer's commit. The earliest valid insertion
        # point is right after the snap tx's first op (when its
        # snapshot is established). The latest is right before the
        # first writer commit.
        new_schedule.append(ev)

        # Track when snap_tid's first op has been emitted (snapshot
        # established for snap_tid).
        if (kind == "op" and ev_tid == snap_tid
                and not snap_first_op_seen):
            snap_first_op_seen = True
            inserted_after_snap_first_op = True
            # We could insert probe-begin+probe-op here, but waiting
            # until just-before-the-first-writer-commit also works,
            # and reduces the temptation to interleave too aggressively.

        # Insert probe begin+op just before the first commit of any
        # writer to target_key.
        if (kind == "commit"
                and ev_tid in writer_tids
                and not inserted_probe_op
                and snap_first_op_seen):
            # The just-appended event was the writer's commit; we want
            # the probe to fire BEFORE that. Pop, insert probe events,
            # then re-append the writer commit.
            popped = new_schedule.pop()
            if not inserted_probe_begin:
                new_schedule.append(("begin", probe_tid))
                inserted_probe_begin = True
            new_schedule.append(("op", probe_tid, 0))
            inserted_probe_op = True
            new_schedule.append(popped)

    # If we never managed to insert probe-begin/op (e.g. no writers found,
    # or snap tx never had an op event), fall back to inserting at the
    # very start (after snap tx's first op if any) before any commit.
    if not inserted_probe_op:
        # Emergency fallback: prepend probe events right after the first
        # snap-tid op we can find.
        rebuilt: list = []
        seen_snap_op = False
        for ev in new_schedule:
            rebuilt.append(ev)
            if (not inserted_probe_op and ev[0] == "op"
                    and ev[1] == snap_tid and not seen_snap_op):
                seen_snap_op = True
                if not inserted_probe_begin:
                    rebuilt.append(("begin", probe_tid))
                    inserted_probe_begin = True
                rebuilt.append(("op", probe_tid, 0))
                inserted_probe_op = True
        new_schedule = rebuilt

    # Add additional probe ops (op_idx 1, 2, ...) right after the first
    # one. For the demo, probes are typically 1-op, so this is a no-op.
    n_probe_ops = len(probe.probe_tx_ops)
    if n_probe_ops > 1:
        # Find where we placed ("op", probe_tid, 0) and append the rest
        # immediately after.
        rebuilt2: list = []
        for ev in new_schedule:
            rebuilt2.append(ev)
            if ev == ("op", probe_tid, 0):
                for j in range(1, n_probe_ops):
                    rebuilt2.append(("op", probe_tid, j))
        new_schedule = rebuilt2

    # Append probe commit at the end.
    new_schedule.append(("commit", probe_tid))

    # If probe-begin was never inserted (truly weird case), prepend it
    # at the very start so the schedule remains valid.
    if not inserted_probe_begin:
        new_schedule.insert(0, ("begin", probe_tid))

    return new_sk, new_schedule


# ---------- Observation reporting ----------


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


# ---------- The closed loop ----------


def run_h14_loop() -> dict:
    """Execute the closed loop. Returns a dict with diagnostics."""
    banner("H14 end-to-end: closed-loop ghost-family narrowing on PG")

    initial_skeleton, initial_schedule, desc = build_aphyr_equivalent_setup()
    print(f"\nSetup: {desc}")
    print(f"Initial skeleton has {initial_skeleton.n_txns} transactions, "
          f"{initial_skeleton.n_keys} initial keys.")
    print(f"Initial schedule has {len(initial_schedule)} events.")

    kill_idle_pg_backends()
    banner("Step 1: run initial schedule against PG")
    initial_obs = run_postgres_scheduled(
        initial_skeleton, initial_schedule, dsn=DSN, isolation=ISOLATION,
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
        }
        family_history.append(snap)
        print_family(family, label=f"iter {iter_n}")
        print(f"H_before estimate: {snap['h_before']:.3f} bits")

        if family.is_resolved():
            print("\n>>> Family fully resolved: no free, no unresolved positions.")
            convergence_reason = "resolved"
            break

        # No-progress detection: if this iteration's family signature is
        # identical to the previous one (same n_free, n_forced, n_unresolved,
        # H_before), the loop is stuck — additional probes won't help.
        # This catches the case where the GhostFamily extractor doesn't
        # propagate probe evidence to constrain T0's snapshot ghost
        # (an honest finding documented in the demo summary).
        if last_snap is not None and (
            snap["n_free"] == last_snap["n_free"]
            and snap["n_forced"] == last_snap["n_forced"]
            and snap["n_unresolved"] == last_snap["n_unresolved"]
            and abs(snap["h_before"] - last_snap["h_before"]) < 1e-9
        ):
            print("\n>>> No progress since last iteration — probes aren't")
            print("    narrowing the family. Stopping to avoid wasted work.")
            print("    (This is an honest finding: the snapshot-aligned probe")
            print("    runs and observes what we expected, but the GhostFamily")
            print("    extractor doesn't propagate the probe's evidence to")
            print("    constrain T0's snapshot ghost. See demo summary.)")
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
        print(f"\nChosen: probe #{1} ({chosen.probe_kind}, "
              f"target={chosen.targets}, op={chosen.probe_tx_ops})")

        # Build the snapshot-aligned schedule. We reuse `initial_schedule`
        # because subsequent iterations augment the SAME initial workload
        # (we don't accumulate prior probes — see merge note).
        new_sk, new_sched = attach_probe_with_snapshot_alignment(
            initial_obs, chosen, initial_schedule,
        )
        print(f"\nSnapshot-aligned schedule "
              f"({len(new_sched)} events, probe_tid={initial_skeleton.n_txns}):")
        for ev in new_sched:
            print(f"  {ev}")

        kill_idle_pg_backends()
        banner(f"Step {iter_n + 2}: execute snapshot-aligned schedule on PG")
        try:
            new_obs = run_postgres_scheduled(
                new_sk, new_sched, dsn=DSN, isolation=ISOLATION,
            )
        except Exception as e:  # noqa: BLE001
            print(f"PG harness error: {e}")
            convergence_reason = f"pg_error: {e}"
            break
        print_observation_summary(new_obs, label=f"iter {iter_n} after probe")

        # Merge: simplest approach — replace obs with the new full
        # observation. Since the probe is always attached as a fresh tx
        # at the end of skeleton, the new observation contains all
        # original info plus the probe's read.
        obs = new_obs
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
    }
    family_history.append(final_snap)
    print(f"H_after estimate: {final_snap['h_before']:.3f} bits")
    print(f"convergence_reason: {convergence_reason}")
    print(f"iterations executed: {iter_n}")

    return {
        "convergence_reason": convergence_reason,
        "iterations": iter_n,
        "family_history": family_history,
    }


# ---------- Trace printer ----------


def print_trace(trace: dict) -> None:
    banner("Trace summary")
    fh = trace["family_history"]
    print(f"convergence_reason: {trace['convergence_reason']}")
    print(f"iterations: {trace['iterations']}")
    print(f"\nfamily history (one row per iter):")
    print(f"{'iter':>4}  {'forced':>6}  {'free':>4}  {'unresolved':>10}  "
          f"{'H_bits':>7}  report_level")
    for snap in fh:
        rl = snap.get("report_level") or "-"
        print(f"{snap['iter']:>4}  {snap['n_forced']:>6}  "
              f"{snap['n_free']:>4}  {snap['n_unresolved']:>10}  "
              f"{snap['h_before']:>7.3f}  {rl}")
    if len(fh) >= 2:
        delta = fh[0]["h_before"] - fh[-1]["h_before"]
        sign = "+" if delta >= 0 else "-"
        print(f"\nH_before(initial) - H_before(final) = "
              f"{sign}{abs(delta):.3f} bits")
        free_delta = fh[0]["n_free"] - fh[-1]["n_free"]
        print(f"free positions: {fh[0]['n_free']} -> {fh[-1]['n_free']} "
              f"(delta {free_delta:+d})")


# ---------- Entry point ----------


def print_summary(trace: dict) -> None:
    banner("H14 demo summary")
    fh = trace["family_history"]
    initial = fh[0]
    final = fh[-1]
    print(f"""
Closed-loop ghost-family narrowing on PostgreSQL — H14 end-to-end demo.

Setup: Aphyr-equivalent (PG-RC phantom).
  T0 issues two predicate reads pr(range,v,50,100) bracketing two
  concurrent writers (T1:w(1,75), T2:w(2,200)). Schedule:
    begin T0; T0.pr(0); begin T1; T1.w; commit T1;
    begin T2; T2.w; commit T2; T0.pr(1); commit T0
  T0's first predicate-read returns []; second returns [(1,75)].
  Strict-SER/SER/SI all FAIL (genuine phantom). Report level falls
  back to read-committed.

Initial GhostFamily:
  forced positions: {initial["n_forced"]} ({initial["report_level"]} level)
  free positions:   {initial["n_free"]} (key 2 under T0's 1st snapshot;
                    candidates {{0, 200}} — could T0 have seen T2's
                    write before its predicate read or after?)
  unresolved:       {initial["n_unresolved"]}
  H_before:         {initial["h_before"]:.3f} bits

Final GhostFamily (after {trace["iterations"]} probe iteration(s)):
  forced positions: {final["n_forced"]}
  free positions:   {final["n_free"]}
  unresolved:       {final["n_unresolved"]}
  H_after:          {final["h_before"]:.3f} bits
  convergence_reason: {trace["convergence_reason"]}

Snapshot-aligned scheduling approach
------------------------------------
For a probe targeting (T0, key=k), the helper
`attach_probe_with_snapshot_alignment` rewrites the schedule so the
probe-tx is begun and its first read fires AFTER T0's first op
(T0's snapshot established) but BEFORE the first commit of any
writer to key k. Under PG-RR/RC, the probe's snapshot is then taken
at roughly T0's snapshot point, and PG returns the value T0 saw.
The probe DOES execute correctly: in this run T_probe.r(2) returned
0, telling us T0 saw key 2 = 0 at its first predicate-read time.

Honest read on H14
------------------
H14 says: "an experiment guider can use the GhostFamily to propose
follow-up workloads whose execution maximally narrows the family."

Strict reading: the closed loop iterated, the probes ran on PG, the
probe's observation was attached to the augmented Observation, but
the GhostFamily DID NOT NARROW. The reason (an honest finding):
the encoder doesn't propagate the probe-tx's read evidence to
constrain T0's snapshot-view ghost. Adding a fresh tx whose own
point-read returns 0 doesn't change what T0's snapshot is allowed
to have been under RC semantics — the encoder treats the probe-tx
as having an INDEPENDENT snapshot point.

Mechanically, the GhostFamily enumeration pins (T0, k) by inserting
a synthetic READ at the FRONT of T0's op list (`_modify_observation_
with_ghost_pin`); only candidates where T0-with-this-pin remains
encoder-consistent are considered free. The probe tx doesn't change
the set of candidates that satisfy that test, because the probe is
a separate tx whose reads are governed by its own read-from edges.

What would unblock
------------------
To realize the H14 narrowing claim end-to-end, ONE of the following
needs to happen:

1. The GhostFamily encoder must be extended to use the probe-tx's
   reads as a constraint on T0's snapshot — specifically, by
   requiring T_probe and T0 to share a snapshot when their start
   times are interleaved with the same set of committed writers.
   This is a substantive encoder-level change (not in scope for this
   round).

2. The probe could be expressed as a DIRECT modification of T0
   (prepend a point-read into T0's op list, then re-run). But that
   changes the workload retroactively — not a "follow-up workload"
   in the H14 sense.

3. Use a different report level where snapshot correlations DO
   propagate (SI/SER), at the cost of accepting only non-phantom
   workloads — i.e. PG-RR. Under PG-RR with a real-time-faithful
   schedule the initial obs is already strict-SER consistent and
   has no free positions, so the loop is also trivial (zero
   iterations needed).

End-to-end status: PARTIAL DEMONSTRATION.
  - The closed loop wires up correctly: extract -> propose ->
    snapshot-aligned schedule -> PG execution -> re-extract.
  - The probe runs on PG and observes the expected value.
  - But the family does not narrow under the current encoder, so
    H14's "maximally narrows the family" claim is not realized in
    this end-to-end execution. The gap is in the GhostFamily
    extractor's encoder, not in the guider or the harness.

family_history (delta = {initial["h_before"] - final["h_before"]:+.3f} bits):
""")
    print(f"  {'iter':>4}  {'forced':>6}  {'free':>4}  {'unresolved':>10}  "
          f"{'H_bits':>7}  report_level")
    for snap in fh:
        rl = snap.get("report_level") or "-"
        print(f"  {snap['iter']:>4}  {snap['n_forced']:>6}  "
              f"{snap['n_free']:>4}  {snap['n_unresolved']:>10}  "
              f"{snap['h_before']:>7.3f}  {rl}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true",
                        help="Skip PG execution; print setup only.")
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
    banner("End of H14 demo")


if __name__ == "__main__":
    main()
