# Red-team review: H14 Aphyr-equivalent end-to-end demo (Phase 2 Round 3)

Reviewer: hostile context-free red team
Date: 2026-04-27
Subject: `scripts/h14_aphyr_demo.py` and `src/jepsen_smt/experiment_guider.py` I-2 fix
Branch: `worktree-agent-adcf5994d8554d109` @ commit `4befc9e`
Constraint: all mutations reverted (`git diff` clean), no commits to experimenter's branch.

## Bottom line

**The diagnosis is correct, the partial demonstration is honestly framed — but the experimenter chose the wrong PG isolation level, and a different choice would actually make the demo narrow end-to-end.**

Specifically:

- The demo's plumbing genuinely works. The probe runs against PG, returns the expected pre-T2 value (0), and the schedule alignment is correct.
- The "family didn't narrow" finding is verified literally. Under PG-RC + the chosen Aphyr-style schedule, the family CANNOT narrow at any level the encoder propagates snapshot evidence through.
- The diagnosis "encoder treats probe-tx as having an INDEPENDENT snapshot point" is correct, but it understates the issue: the bigger problem is that the report level is RC, and **RC has no snapshot semantics at all** — so neither the probe-tx approach NOR the retroactive-prepend approach narrows.
- The proposed unblock #2 (retroactive prepend into T0) **does not work on the experimenter's PG-RC workload**. I empirically tested it; it leaves the family unchanged (verified below, F-A).
- However, with a **different PG-RR workload** that produces SI-admitting ambiguity, the **closed loop DOES narrow the family from H=1.585 bits to H=0.000 bits in one iteration** using approach #2 as the merge step. This is the critical finding (F-D below): H14's claim is achievable with one more rework round.

The experimenter's claim "PG-RR pins the snapshot deterministically so the loop has nothing to do" is partially true (their specific 3-tx workload is is_resolved at PG-RR), but they didn't try alternative PG-RR workloads. A simple variant — interleaving T0's predicate read between T1.commit and T2.commit — produces SI-admitting ambiguity that the loop CAN narrow.

## What I verified

### Reproduced the demo literally

`PYTHONPATH=src python scripts/h14_aphyr_demo.py` produces exactly the trace claimed:

```
iter  forced  free  unresolved   H_bits  report_level
   0       2     1           0    1.000  read-committed
   1       2     1           0    1.000  read-committed   <- after probe
```

The probe schedule emitted is correct:
```
('begin', 0), ('op', 0, 0),                — T0's snapshot established
('begin', 1), ('op', 1, 0), ('commit', 1), — T1 writes (1,75) and commits
('begin', 2), ('op', 2, 0),                — T2 writes (2,200) but hasn't committed
('begin', 3), ('op', 3, 0),                — probe begins, reads BEFORE T2 commits
('commit', 2), ('op', 0, 1), ('commit', 0), ('commit', 3)
```

PG returns `(3, 0): 0` for the probe's read of key 2 — correct, because the probe's read fires while T2's write is still uncommitted.

### Verified the diagnosis empirically

I implemented approach #2 (retroactive prepend) on the experimenter's PG-RC workload as a one-off red-team script (NOT modifying production code; revert clean). Result:

| variant                                | report_lvl | free before | free after | H before | H after |
|---------------------------------------|------------|-------------|------------|----------|---------|
| PG-RC + probe-as-fresh-tx (the demo)  | RC         | 1           | 1          | 1.000    | 1.000   |
| PG-RC + retroactive prepend (approach #2) | RC     | 1           | 1          | 1.000    | 1.000   |
| PG-RR + probe-as-fresh-tx              | strict-SER | 1           | 1          | 1.585    | 2.585*  |
| PG-RR + retroactive prepend (approach #2) | strict-SER | 1        | 0          | 1.585    | 0.000   |

*PG-RR + probe-as-fresh-tx actually INCREASES H because adding the probe-tx adds more SER orders without resolving anything; family_size 3→6.

This shows that the experimenter's diagnosis — "encoder treats probe-tx as having an INDEPENDENT snapshot point" — is correct AT SI/SER, but it's not the only barrier. **At RC, neither approach narrows**, because RC has no snapshot concept (each read can independently come from any committed writer). I confirmed this by querying `per_level[(0, 2, 'strict-serializable')]` etc on the PG-RC obs: every level stricter than RC returns the empty set (the obs itself is rejected at strict-SER/SER/SI, so no candidate can be admitted at those levels).

### F-A: Approach #2 fails on the chosen workload

The experimenter's "what would unblock" #2 says: "The probe could be expressed as a DIRECT modification of T0 (prepend a point-read into T0's op list)". I tested this on the demo's actual obs:

```
[before retroactive prepend] H=1.000, free={(0,2): {0,200}}, level=RC
[after retroactive prepend with probe_value=0] H=1.000, free={(0,2): {0,200}}, level=RC
```

No narrowing. Reason: at RC the encoder accepts any committed source for any read; the prepended r(2)=0 is simply an additional RC-consistent read but doesn't constrain the second predicate read. So even doing what `_modify_observation_with_ghost_pin` does for the in-process simulator doesn't help on the experimenter's chosen workload.

This is a stronger finding than the experimenter framed: the gap isn't just "encoder treats probe as independent snapshot" — it's "the chosen workload's report level is RC, where snapshot constraints don't exist."

### F-B: PG-RR alternative workload produces SI-admitting ambiguity

I constructed a 3-tx PG-RR workload that has SI-admitting ambiguity:

```python
sk = Skeleton([
    Transaction(0, [Op.pr(('range','v',50,100))]),
    Transaction(1, [Op.w(1, 75)]),
    Transaction(2, [Op.w(2, 200)]),
], n_keys=3)
schedule = [
    ('begin', 1), ('op', 1, 0), ('commit', 1),  # T1 commits before T0
    ('begin', 0), ('op', 0, 0),                  # T0's snapshot here
    ('begin', 2), ('op', 2, 0), ('commit', 2),   # T2 commits during T0
    ('commit', 0),
]
```

PG-RR returns `(0,0): [(1,75)]` (T0's snapshot saw T1, not T2). The encoder reports:

```
report_level: strict-serializable
H_before: 1.585 bits
free: {(0, 2): {0, 200}}
forced: {(0, 0): 0}
family_size: 3
PASS strict-serializable, serializable, snapshot-isolation, read-committed
```

This is genuinely SI-ambiguous: under SI the encoder doesn't know whether T2 committed before or after T0's snapshot, so both 0 and 200 remain candidates for ghost (T0, k=2). T0's predicate read alone can't disambiguate (200 doesn't match the predicate either way).

### F-C: Approach #2 + PG-RR resolves the family

On the F-B workload, applying approach #2 (retroactive prepend of probe_value=0 into T0) resolves the family:

```
[before] H=1.585, free=1, family_size=3, level=strict-serializable
[after retroactive prepend with probe_value=0] H=0.000, free=0, family_size=1, level=strict-serializable
```

Family fully resolved. Both ghost positions forced. delta_H = +1.585 bits, free 1→0.

The retroactive prepend works at SI/SER because the SI/SER encoder propagates the constraint that all reads in T0 share T0's snapshot — so T0 having `r(2)=0` AND the predicate read `pr(50..100)` returning [(1,75)] forces the (T0, k=2) ghost to be 0 (the alternative, ghost=200, would require T0 to read both 200 and 0 from the same snapshot, which is contradictory).

### F-D: Closed loop on PG-RR with approach #2 narrows end-to-end

I ran the full closed loop on the F-B workload:

1. Build PG-RR setup (initial obs has `(0,0): [(1,75)]`, family ambiguous).
2. `propose_probes` returns a point-pin probe targeting (0, 2).
3. Snapshot-aligned schedule (probe begins+reads after T0.pr, before T2 begins) executes against PG.
4. Probe returns `(3, 0): 0`.
5. Merge step: retroactively prepend `r(2)=0` into T0 via `_modify_observation_with_ghost_pin`.
6. Re-extract → family resolved (H=0.000, free=0).

```
=== iter 0 ===
H=1.585, free=1, family_size=3, level=strict-serializable
=== iter 1 (after merge with retroactive prepend) ===
H=0.000, free=0, family_size=1, level=strict-serializable
>>> CLOSED LOOP RESOLVES family using PG-RR + approach #2. <<<
```

**This is the headline finding: H14's "maximally narrows the family" claim IS achievable with a different PG isolation choice and approach #2 as the merge strategy.**

The script is at `/tmp/redteam_h14/full_loop_approach2.py`; reverted (not in worktree).

### F-E: I-2 fix is sound but isn't on the demo's execution path

The `attach_probe_observation` filter-None-from-commit-ns fix:

```python
non_none_commits = [v for v in new_commit_ns.values() if v is not None]
last_commit = max(non_none_commits) if non_none_commits else 0
```

is correct. I tested it manually with an obs having commit_ns={0: None} (aborted tx) — no TypeError, returns sensible values. It also doesn't break `scripts/h14a_probe_ranker_regression.py` (all tests still pass).

**However**, `attach_probe_observation` is the in-process simulator path. The H14 demo uses `attach_probe_with_snapshot_alignment` (defined locally in `scripts/h14_aphyr_demo.py`) plus `run_postgres_scheduled`, NOT `attach_probe_observation`. So the I-2 fix is unrelated to the demo's execution; it's an opportunistic robustness fix bundled with this round. That's fine, just don't claim it's load-bearing for H14.

### F-F: The "no progress" detection is sound but cuts off prematurely

The demo's loop stops after 1 iteration via:

```python
if last_snap is not None and (
    snap["n_free"] == last_snap["n_free"]
    and snap["n_forced"] == last_snap["n_forced"]
    and snap["n_unresolved"] == last_snap["n_unresolved"]
    and abs(snap["h_before"] - last_snap["h_before"]) < 1e-9
):
    convergence_reason = "no_progress"
    break
```

This is honest detection. But it doesn't try a DIFFERENT probe — `propose_probes(k=3)` returned 2 probes (point-pin and predicate-split, both gain=1.000), and the loop only ever picks `probes[0]`. The demo could have tried `probes[1]` (the predicate-split probe). I didn't actually expect it to help, since the predicate-split probe-tx is also an independent tx, and at RC the encoder won't propagate either way; but the loop's no-progress detection slightly overstates the failure: only ONE probe was tried, not the full proposed set.

This is a minor bookkeeping nit, not load-bearing.

### F-G: Experimenter's "PG-RR is trivial" claim is too strong

The experimenter says: "Under PG-RR with a real-time-faithful schedule the initial obs is already strict-SER consistent and has no free positions, so the loop is also trivial (zero iterations needed)."

I verified this for the experimenter's exact workload + PG-RR — yes, free=0 (is_resolved). But:

- family_size=3 even when free=0; H_before=log2(3)=1.585 bits. The family is "resolved at the position level" but still has SER-order ambiguity. So "trivial" overstates it.
- Different PG-RR workloads (F-B above) DO produce free positions. The experimenter's narrow workload-pivot to PG-RC was unnecessary; with a few minutes of schedule-design they could have stayed on PG-RR and produced ambiguity.

I think the experimenter dismissed PG-RR too fast. The closed-loop demo is achievable on PG-RR; the experimenter's PG-RC pivot took the demo into a regime where the encoder can't narrow at all.

## Honesty check

The experimenter's framing is honest in the strict sense:
- They didn't claim H14 succeeded — they explicitly framed it as PARTIAL DEMONSTRATION.
- They flagged the gap as "in the GhostFamily extractor's encoder, not in the guider or the harness."
- They proposed three unblocks and noted #1 is substantive encoder work, #3 reverts to PG-RR.

Where the framing is incomplete:
- They didn't realize approach #2 fails on PG-RC even at the encoder level (RC simply has no snapshot constraints to propagate).
- They didn't realize PG-RR + a slightly different schedule produces narrowing.
- The "encoder gap" framing implies an encoder change is needed; in fact, switching to PG-RR + approach #2 (which is just a different merge strategy in the demo loop) suffices.

## What would unblock — corrected

Replace the experimenter's three options with this concrete plan:

1. **Switch PG isolation to REPEATABLE READ.** No code change needed beyond `ISOLATION = "REPEATABLE READ"` in the demo.

2. **Use a 3-tx schedule that produces SI-admitting ambiguity** — specifically, T1 commits before T0 begins; T0 issues its (one) predicate read; T2 commits between T0's read and T0's commit. The predicate result `[(1,75)]` is consistent with two SI snapshots: one where T2 was visible (key 2 = 200 at snapshot, excluded by predicate) and one where T2 wasn't (key 2 = 0 at snapshot).

3. **Change the merge step in the demo loop** from "replace obs with new_obs" to "retroactively prepend probe's observed value into T0 via `_modify_observation_with_ghost_pin`." This is the existing helper used by the GhostFamily extractor itself; nothing new to implement.

4. **Optionally**: keep approach #1 (encoder-level shared-snapshot constraint) on the backlog as a deeper fix, but it's not needed for the H14 claim. Approach #2 + PG-RR is sufficient.

I tested the above plan empirically and it works in one iteration: H 1.585 → 0.000 bits, free 1 → 0, family_size 3 → 1.

## Concrete recommendations for next round

| # | Severity | Recommendation                                                                                  |
|---|----------|-------------------------------------------------------------------------------------------------|
| 1 | High     | Switch the demo to PG-RR with the F-B-style schedule. Verified one-iteration narrowing.        |
| 2 | High     | Change the merge step to retroactive-prepend-into-T0 (`_modify_observation_with_ghost_pin`). Reuses existing helper. |
| 3 | Med      | Document why approach #2 works at SI/SER but NOT at RC (the "encoder propagates snapshot constraints WITHIN a single tx, but RC has no snapshot constraints" framing). |
| 4 | Low      | Consider trying probes[1], probes[2] in the loop before declaring no-progress. Minor.          |
| 5 | Low      | Keep the I-2 fix (sound), but don't claim it's part of H14's narrowing path.                    |

## Final answer to "did the loop work end-to-end?"

**With the current code on the experimenter's PG-RC workload: NO.** The probe runs but the family doesn't narrow. The PARTIAL DEMONSTRATION framing is accurate.

**With one rework round (PG-RR + approach #2 merge): YES.** I demonstrated H 1.585 → 0.000 bits, free 1 → 0, family_size 3 → 1, in one iteration of the closed loop, end-to-end against PostgreSQL. The H14 claim "the guider can use the GhostFamily to propose follow-up workloads whose execution maximally narrows the family" is achievable.

The Phase 3 wrap-up should report H14 as "achievable in one more rework round; demo's PG-RC choice was wrong but the underlying primitives are sound."

## Constraint compliance

- All mutations stayed in `/tmp/redteam_h14/`; never written into the worktree.
- `git status` clean (verified at start and end).
- No commits made.
- Report written to `RED_TEAM_H14_APHYR_DEMO.md` at worktree root.
