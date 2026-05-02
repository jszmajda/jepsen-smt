# RED_TEAM_H14A_PROBE_RANKER_R2_PRIME

Adversarial review of the E2' rework that addresses R2 findings on the
H14a probe ranker.
Target commit: `30723f6` on `worktree-agent-a92064221bdb73602`.
Reviewer: hostile context-free red-team.
Time spent: ~30 min.

## Verdict

The rework **closes all five R2 findings** on the targets they address.
F-A (framing), F-B (mock-execute fidelity), F-C (skeleton plumbing),
F-D (predicate-split cap), and F-F (status wording → three-way) all
pass adversarial scrutiny on the demo case and on additional synthetic
cases I constructed.

The "honest" reframing in F-A/F-B is, in fact, honest: under the naive
"probe runs after all commits" schedule the probe genuinely makes the
family LARGER (estimate 1.000 bits, actual delta -1.000 bits on the
demo case; -1.322 bits on the multi-free case I constructed). The
rework's own commit message and the demo's printed NOTE call this out
clearly. **E3 cannot do an end-to-end "narrowing" demo with the current
schedule** — it must either implement snapshot-aligned scheduling, or
use the helpers as-is and report negative narrowing as the calibration
result. This is the load-bearing finding the experimenter surfaces, and
it is correct.

I found **two issues with the rework** — one minor wording bug
(F-F's three-way status mis-classifies a band of "moderate undershoot"
as "BRACKETS"), and one new sharp edge introduced by `attach_probe_
observation` (TypeError on `commit_ns` containing any `None`). Neither
blocks E3, but both should be on E3's radar.

E3 can build on this rework without hitting the IndexErrors that R2
flagged. The calibration framing is now honest enough that E3 won't be
embarrassed by post-PG-replay reality.

## What I checked

1. Reproduced `scripts/h14a_probe_ranker_demo.py` and
   `scripts/h14a_probe_ranker_regression.py` — both produce exactly
   the experimenter's reported numbers (estimate 1.000, actual delta
   -1.000, family grows from 3 SER orders → 6).
2. Mutation-tested each of F-B, F-C, F-D — verified the corresponding
   regression test fires when the fix is reverted.
3. Edge cases for `attach_probe_to_skeleton`: empty skeleton (n_txns=0),
   single-tx skeleton, multi-op probe, empty probe_tx_ops.
4. Edge cases for `attach_probe_observation`: out-of-range tid in
   probe_read_results (raises ValueError), out-of-range op_idx
   (raises ValueError), empty obs, predicate-read probes, multi-op
   probes, **None-valued commit_ns** (TypeError — see I-2 below).
5. F-D cap formula on synthetic free-sets of size {2, 3, 4, 8} —
   produces sensible values (1.000, 1.585, 2.000, 3.000 bits) matching
   the new `min(log2(|free|), log2(m_numeric+1))` rule.
6. Searched for residual "lower bound" / "conservative" / "under-promise"
   wording in the rework code: only negative mentions remain ("NOT a
   lower bound", "Report status without claiming 'lower bound'").
7. Calibration math on a NON-demo case (multi-free with 2 free
   dimensions, |free|=2 each) — same overshoot story holds: estimate
   1.000 bits, actual delta -1.322 bits. Honest finding generalizes.
8. Walked the snapshot-aligned-scheduling thought experiment: confirmed
   the helper hardcodes "after all existing commits" timing (cannot
   currently express snapshot-aligned scheduling). See I-3 below.

## Findings

### Cleanly closed

- **F-A (framing).** All "lower bound" / "conservative under-promise"
  language has been removed or negated. Module docstring at line 18
  reads "The estimate is NOT a lower bound." `Probe.expected_info_gain`
  docstring at line 101 reads "Higher is better, but NOT a lower bound."
  `_point_pin_info_gain` docstring at line 198 explicitly says "the
  estimate can *overshoot*" with the worked correlation example
  (3-of-4 SER-consistent: expected delta 0.918 bits vs estimate 1.000
  bits) embedded inline. The behavioral claim — estimate > actual under
  the naive schedule — is asserted in the F-B regression test.

- **F-B (mock-execute fidelity).** The new `attach_probe_observation`
  helper attaches the probe as a NEW transaction (not as a synthetic
  prepended read on T0), with new `start_ns`/`commit_ns` placed AFTER
  the latest existing commit. Mutation-test confirmed: if I revert
  the fix to the old "snapshot-pin via prepended T0 read" semantics,
  the regression test's `assert pos in new_family.free_versions` fires
  (the mutated mock collapses the targeted ghost position; the new
  schedule-faithful mock leaves it free). On the demo, the new mock
  produces actual_delta=-1.000 bits (family grows by adding fresh-tx
  SER orderings) — the honest "current schedule provides no info-gain
  on T0's snapshot" reading.

- **F-C (skeleton plumbing).** `attach_probe_to_skeleton(obs, probe)`
  returns a `(Skeleton, schedule)` pair where the new skeleton has
  `n_txns + 1` transactions — the probe tx attached at `probe_tid =
  obs.skeleton.n_txns`, matching the schedule. I drove the schedule
  through `run_postgres_scheduled`'s exact index-checking logic
  (lines 222-258 of harness.py) and confirmed no IndexError. Mutation
  test: reverting the helper to return `obs.skeleton` directly
  (the pre-fix bug) immediately produces an OOB tid reference (tid=3
  >= n_txns=3) on the demo. Regression catches.

- **F-D (predicate-split cap).** `_predicate_split_info_gain` now uses
  `min(log2(|free|), log2(m_numeric + 1))` instead of `min(1.0,
  log2(m))`. Verified literally on synthetic free-sets:

  | \|free\| | m_numeric | new gain (bits) | old gain (bits) |
  |--------|-----------|-----------------|-----------------|
  | 2 | 1 | 1.000 | 1.000 |
  | 3 | 2 | 1.585 | 1.000 (capped) |
  | 4 | 3 | 2.000 | 1.000 (capped) |
  | 8 | 7 | 3.000 | 1.000 (capped) |

  Mutation: reverting to old `min(1.0, log2(m))` produces 1.000 on the
  |free|=4 case; the F-D regression test asserts 2.000, fires.
  Backward-compat preserved on the small cases the demo emits.

- **F-F (status wording — three-way).** The demo replaces the binary
  "well-calibrated lower bound" with three statuses: "estimate brackets
  actual (within tolerance)", "estimate OVERSHOOTS actual (under naive
  after-all schedule)", or "estimate UNDERSHOOTS actual". On the demo,
  the OVERSHOOTS status fires correctly (estimate 1.000 > actual -1.000).
  But see I-1 below: the boundary between BRACKETS and UNDERSHOOTS is
  asymmetric and lets some legitimate undershoots slip into BRACKETS.

### New issues introduced by the rework

#### I-1 (low — wording, F-F partial). UNDERSHOOTS branch is
under-reachable; some undershoots mis-report as BRACKETS.

The status logic in `mock_execute_top_probe` is:
```python
if est <= actual + 0.05 and est >= max(0.5 * actual, 0.0):
    status = "estimate brackets actual (within tolerance)"
elif est > actual + 0.05:
    status = "estimate OVERSHOOTS actual (under naive after-all schedule)"
else:
    status = "estimate UNDERSHOOTS actual"
```

The BRACKETS condition is `est <= actual + 0.05 AND est >= 0.5 * actual`.
That collapses UNDERSHOOTS to "est < 0.5 * actual". Concrete cases:

| est | actual | reported | should be |
|-----|--------|----------|-----------|
| 1.000 | 1.500 | BRACKETS | UNDERSHOOTS |
| 1.000 | 2.000 | BRACKETS | UNDERSHOOTS |
| 1.000 | 2.500 | UNDERSHOOTS | UNDERSHOOTS |

A 50% relative undershoot is reported as "brackets". This is the same
class of wording bug that F-F was supposed to close (the original F-F
flagged the asymmetry of `est <= actual + 0.05` allowing `est > actual`
into "lower bound"). The rework swapped one asymmetric tolerance for
another. Low severity — the demo's actual case (est=1.000, actual=-1.000)
correctly hits OVERSHOOTS, and a real probe that genuinely undershoots
by ≥2× would be reported correctly. But the 1.0–2.0× actual band is
mis-classified.

Suggested fix: simpler symmetric tolerance, e.g.
```python
if abs(est - actual) <= 0.05:
    status = "BRACKETS"
elif est > actual:
    status = "OVERSHOOTS"
else:
    status = "UNDERSHOOTS"
```

#### I-2 (medium — new sharp edge in attach_probe_observation).
TypeError when any `commit_ns` value is `None`.

The helper does:
```python
last_commit = max(new_commit_ns.values()) if new_commit_ns else 0
```

`Observation.commit_ns` is typed `dict[int, Optional[int]]` — `None` is
a legal value (txs that never reached a commit-event line; aborted-
during-begin paths in the harness leave commit_ns un-populated for
those tids). When any value is `None`, `max(...)` raises
`TypeError: '>' not supported between instances of 'NoneType' and 'int'`.

I reproduced this with a 2-tx observation where tx 1 is aborted and
its commit_ns is None: the helper crashes. The harness's normal write
paths (run_postgres_scheduled) fill in commit_ns numerically on every
abort branch I checked, BUT (a) the type contract permits None and
(b) callers building Observations from corpora / fixtures (cf.
`scripts/h14a_probe_ranker_demo.py:make_obs`, which sets a default
`commit_ns` via dict comprehension) may legitimately leave None.

This is a regression introduced by the F-B fix. The pre-fix mock
(`_modify_observation_with_ghost_pin`) didn't recompute commit_ns at
all — so this brittleness was new in E2'.

Suggested fix:
```python
numeric_commits = [v for v in new_commit_ns.values() if v is not None]
last_commit = max(numeric_commits) if numeric_commits else 0
```

The regression suite doesn't test this; an E3 caller passing in a
fixture with an aborted-but-uncommitted tx will hit it.

#### I-3 (informational — design constraint, not a bug).
The helper hardcodes "after all existing commits" timing — cannot
express snapshot-aligned scheduling.

```python
last_commit = max(new_commit_ns.values()) if new_commit_ns else 0
new_start_ns[probe_tid] = last_commit + 1
new_commit_ns[probe_tid] = last_commit + 2
```

If E3 wants to simulate snapshot-aligned scheduling (probe begins
during T0's lifetime, before T1/T2 commit, so its snapshot view
matches T0's), the current helper can't express that — start_ns and
commit_ns are forced to "after all". I confirmed this by passing
`{(probe_tid, 0): None}` (the "snapshot-aligned ground truth" probe
result for the Aphyr case) to the helper and feeding the result to
`extract_ghost_family`: the timing makes the probe look like a fresh
post-history tx that read ABSENT for k=2, but T2 inserted 200 — the
extractor doesn't catch the contradiction (under SER) and just leaves
the position free, giving misleading narrowing.

This isn't a bug in E2's scope — the rework's stated goal is
schedule-faithful for the naive after-all schedule, and that's what
it delivers. But E3's plan to "refine to snapshot-aligned scheduling"
will require either:
- extending `attach_probe_observation` to accept caller-supplied
  `(probe_start_ns, probe_commit_ns)`, OR
- introducing a parallel `attach_probe_observation_snapshot_aligned`
  helper that places probe timing before specific commits.

E3 should be aware of this before designing the snapshot-aligned demo.

## Detection-power matrix (mutations)

| Mutation | Regression that should fire | Fired? |
|----------|---------------------------|--------|
| F-D revert: `min(1.0, log2(m))` | `test_predicate_split_cap_log2_m_plus_1` | yes — gain=1.000 != expected 2.000 |
| F-C revert: return `obs.skeleton` | `test_attach_probe_to_skeleton_no_indexerror` | yes — tid=3 >= n_txns=3 |
| F-B revert: snapshot-pin semantics | `test_attach_probe_observation_schedule_faithful` | yes — pos collapses out of free_versions |
| F-A revert (docstring only) | (no behavioral test) | F-A is wording; F-B test indirectly checks behavior |
| F-F revert (status text only) | (no regression test in suite) | NOT covered by suite |

F-F has no regression test. A typo (or my I-1 wording bug) wouldn't be
caught. Low severity but worth noting: 4 of the 5 R2 fixes are
mutation-tested; F-F is not.

## Edge cases (all pass)

- `attach_probe_to_skeleton` on empty skeleton → produces 1-tx skeleton.
- `attach_probe_to_skeleton` on probe with empty `probe_tx_ops` → produces
  a no-op probe tx (sensible).
- `attach_probe_to_skeleton` on multi-op probe → all ops appear in tx.
- `attach_probe_observation` with out-of-range `tid` → ValueError.
- `attach_probe_observation` with out-of-range `op_idx` → ValueError.
- `attach_probe_observation` on predicate-read probe → predicate_reads
  populated correctly.
- `attach_probe_observation` on multi-op probe → reads dict has both ops.
- `propose_probes` followed by `attach_probe_to_skeleton` on
  unresolved-point-pin probes (budget-exhausted family) → works.

## Calibration verification (independent of regression test)

Demo case: free `{200, ABSENT}` at `(T0, k=2)`.
- `H_before` (family_size=3 SER orders) = log2(3) = **1.585 bits**
- `H_after` (family_size=6 SER orders post-probe) = log2(6) = **2.585 bits**
- actual_delta = -1.000 bits ✓ (matches experimenter's claim)
- estimate (per-dim, log2(2)) = +1.000 bits ✓

Multi-free case (key 2 + key 3, |free|=2 each):
- H_before (family_size=12 SER orders) = log2(12) = 3.585 bits
- H_after (family_size≈30) = 4.907 bits
- actual_delta = -1.322 bits ✓ (overshoot generalizes)

## Net recommendation

**Sign off on R2'.** All five R2 findings are addressed. The rework is
honest about what the current naive schedule can deliver (negative
info-gain on the targeted snapshot ghost position). E3 has a clean
foundation:

1. `attach_probe_to_skeleton(obs, probe)` returns a runnable
   `(Skeleton, schedule)` pair without IndexError.
2. `attach_probe_observation(obs, probe, results)` provides
   schedule-faithful in-process simulation.
3. The estimate framing has shifted from "lower bound" to "best-effort
   approximate" with explicit over/undershoot caveats.

For E3, two minor follow-ups:
- **I-1** (status wording): tighten the BRACKETS/UNDERSHOOTS boundary.
- **I-2** (None commit_ns): make `attach_probe_observation` resilient
  to None-valued commit_ns. Trivial 2-line fix.
- **I-3** (snapshot-aligned timing): when E3 implements the
  snapshot-aligned schedule refinement, extend the helper to accept
  caller-supplied probe timing.

None of these block E3. The narrowing claim, when E3 finally has a
snapshot-aligned probe, will be measurable using the same helpers
once I-3 is addressed.

## Constraints honored

- All adversarial tests run from `/tmp/`. No source files touched.
- `git status` clean (only this report added).
- No commits to the experimenter's branch.
