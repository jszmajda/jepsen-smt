# RED_TEAM_H14A_PROBE_RANKER

Adversarial review of H14a (`experiment_guider.propose_probes`).
Target commit: `bfc6e58` on `worktree-agent-a019fdcd65fa54553`.
Reviewer: hostile context-free red-team.
Time spent: ~30 min.

## Verdict

The in-process scoring + ranking layer **substantially survives** the
attack pass. The API does what it claims: takes a `GhostFamily` plus
`Observation`, emits a list of `Probe`s ranked by an information-gain
estimate, with point-pin probes correctly outranking predicate-split
probes whenever a free dimension has m≥2 candidates. Edge cases
(resolved family → empty list, unresolved-only family → unresolved
probes only, F2'/F5' caveats handled by construction) all work as
advertised. Mutating the gain function and the probe-builders correctly
degrades output.

The "defensibly supported" claim is borderline-fair for E2 scope, but
**three real findings should be on E3's radar** before any end-to-end
demo claim is made: (F-A) the per-dimension lower-bound framing breaks
when ghost positions are correlated; (F-B) the mock-execute path is not
faithful to the schedule the probe emits, so the demo's "1.000 estimate
< 1.585 actual" is achieved by a stronger constraint than a real PG
probe would supply; (F-C) `schedule_events` references a `probe_tid`
that does not exist in `obs.skeleton.transactions`, so the schedule is
NOT directly runnable through `harness.run_postgres_scheduled` without
the caller manually extending the skeleton.

None of these block E2's narrow claim ("ranker on top of GhostFamily,
in-process"). All three matter for E3.

## What I checked

1. Reproduced `scripts/h14a_probe_ranker_demo.py` — demo output matches
   the experimenter's reported numbers exactly (top probe gain=1.000,
   actual delta=1.585, family collapses 3 SER orders → 1).
2. Walked the schedule shape against `harness.run_postgres_scheduled`'s
   accepted format.
3. Mutated `_point_pin_info_gain` to constants and randoms; verified
   ranker behaves accordingly.
4. Calibration test on a synthetic family with `|free|∈{2,4,8}`:
   point-pin gains correctly emit as 1.000, 2.000, 3.000 in descending
   rank order. Predicate-split caps at 1.000 across all three.
5. Verified `per_level['rc']` is never read by `experiment_guider.py`
   (F2' caveat genuinely handled).
6. Verified `unresolved_versions` is checked separately and yields
   `gain=0.0` `unresolved-point-pin` probes (F5' caveat handled).
7. Constructed a correlated family by hand and computed the actual
   expected info-gain of pinning vs. the per-dim estimate.
8. Read `_modify_observation_with_ghost_pin` and contrasted what it
   pins against what the emitted `schedule_events` would produce.

## Findings

### F-A (medium-high) — "Conservative under-promise" framing fails under correlation

The H14a docstring says "the actual delta can exceed the estimate" and
the demo agrees (estimate 1.000 < actual 1.585). The implication is the
estimate is a *lower* bound. **It is not, in general.**

When ghost positions are correlated through SER ordering (i.e.
`family_size < product_pos(|free_versions[pos]|)`) and the correlation
is asymmetric, the **expected** actual delta over the random outcome of
the pin is strictly less than `log2(m_pos)`.

Worked example. Suppose two free positions, each with `m=2`, but only
3 of 4 combinations are SER-consistent: `{(1,1), (1,2), (2,2)}`. Then
`free_versions[(0,1)] = {1,2}`, `free_versions[(0,2)] = {1,2}`,
`family_size = 3`, `H_before = log2(3) ≈ 1.585`.

Pin `(0,1)`:
- with probability `2/3` (matching uniform over surviving combos),
  the pin returns 1 → 2 combos survive → `H_after = 1.0` → delta = 0.585
- with probability `1/3`, the pin returns 2 → 1 combo survives →
  `H_after = 0.0` → delta = 1.585

Expected delta = `2/3 * 0.585 + 1/3 * 1.585 ≈ 0.918 bits`.
Per-dim estimate = `log2(2) = 1.000 bits`.

**Estimate overshoots actual expected delta by ~0.082 bits (~9%).**
For larger `m` and stronger correlations this gap widens.

The H14a code itself is honest about this: a comment on `_h_before`
says "Not exact when ghost positions interact, but a serviceable cap."
But the docstring of `_point_pin_info_gain` and the demo's
`well_calibrated` print as "well-calibrated lower bound" do not.

Impact for E3: when the ghost family genuinely contains correlated
positions, the ranker may over-promise narrowing. If the PG probe
returns the high-probability outcome, the family won't collapse as
much as the rank score implied. E3's success criterion ("probes narrow
the family") needs to be measured in expectation over outcomes, not
worst-case.

Mitigation suggestion: for E3, when `family_size` is computed and
strictly less than `product(|free|)`, switch to an
expectation-conditioned estimate, OR caveat the score language as
"upper bound under independence" rather than "lower bound."

### F-B (high for E3) — Mock-execute is not faithful to the emitted schedule

`scripts/h14a_probe_ranker_demo.py:mock_execute_top_probe` calls
`_modify_observation_with_ghost_pin(obs, snap_tid, 0, k, pinned)`,
which prepends a synthetic READ at op_idx=0 of T0 (the snapshot tx).
This pins **T0's snapshot view** of key `k` to `pinned`.

But the `schedule_events` that the same probe emits places the probe
op as a NEW transaction `probe_tid = obs.skeleton.n_txns` running
*after* every existing transaction commits. When run against PG, that
probe reads the **post-history value** of `k`, NOT T0's snapshot of
`k`. These two constraints are not equivalent.

Concrete demo: T0 reads predicate empty over keys; T2 inserts (k=2,
v=200). The mock-execute pins "T0 saw k=2 → 200" → forces SER orders
where T2 commits before T0's snapshot. A real PG probe (a fresh tx
reading k=2 at end of schedule) returns 200 *unconditionally* (T2
committed; that's what the table holds); it provides almost no info
about T0's snapshot under SER, because T0's snapshot is independent of
post-T2 state.

So the demo's "family collapses 3 SER orders → 1" is achieved by a
fundamentally stronger constraint than the schedule_events would
produce when actually run against PG. The 1.585-bit "actual delta" is
not the actual delta E3 will see; it's the upper-bound delta under
maximum-information observation.

Impact for E3: a real PG-backed end-to-end demo, using these exact
schedule_events, will narrow the family LESS than the mock-execute
suggests. The 1.000-bit estimate may be the more honest number when
the schedule is run faithfully.

The experimenter notes "Point-pin schedule places probe tx after all
existing commits (simplest; E3 refines)." This is acknowledged. But
the demo's output is presented as evidence that the scoring is
calibrated, and the calibration argument leans on a mock-execute that
provides a different (stronger) constraint than the schedule. The
calibration evidence is therefore weaker than it looks.

Mitigation suggestion for E3: refine the schedule to BEGIN the probe
tx between specific commits to align its snapshot with T0's, or
provide an explicit "snapshot-aligned" point-pin schedule. Until then,
do not present mock-execute results as evidence of point-pin gain.

### F-C (medium for E3 plumbing) — `schedule_events` is not directly runnable

Top probe in the demo emits:
```
('begin', 0), ('op', 0, 0), ('commit', 0),
('begin', 1), ('op', 1, 0), ('commit', 1),
('begin', 2), ('op', 2, 0), ('commit', 2),
('begin', 3), ('op', 3, 0), ('commit', 3),
```

`obs.skeleton.n_txns == 3`; `probe_tid = 3` is one beyond the existing
range. `harness.run_postgres_scheduled` (line 253) checks
`if op_idx >= len(skeleton.transactions[tid].ops)` and rejects out-of-
range ops, BUT crucially it indexes `skeleton.transactions[tid]` for
`tid=3`, which is an out-of-range list access → IndexError.

The `Probe` dataclass exposes `probe_tx_ops` for the caller to splice
into a fresh skeleton, but no helper in the package does this. A
caller who does the natural-looking thing — `run_postgres_scheduled(
obs.skeleton, top.schedule_events)` — gets an IndexError.

This is documented in the `Probe` docstring ("the caller is
responsible for plumbing the augmented skeleton"). But it's a real
footgun and worth a 5-line helper:
```python
def attach_probe_to_skeleton(obs, probe) -> Skeleton:
    new = list(obs.skeleton.transactions) + [
        Transaction(tid=obs.skeleton.n_txns, ops=list(probe.probe_tx_ops))
    ]
    return Skeleton(new, n_keys=obs.skeleton.n_keys)
```

Impact for E3: trivial to fix. Should be done before the E3 demo to
avoid step-by-step glue code in scripts.

### F-D (low) — Predicate-split's 1-bit cap systematically under-ranks

The cap `min(1.0, log2(m))` is honest as a worst-case binary-outcome
bound. But predicate reads on a single key with m candidates can
return up to `m+1` distinct outcomes (`m` numeric values + ABSENT),
so the achievable info gain is `log2(m+1)` bits, not 1.

Worked: free = {1, 100, ABSENT} → 3 possible read results → up to
log2(3) ≈ 1.585 bits achievable. Cap reports 1.0.

This systematically under-ranks predicate-split probes. Doesn't break
the current demo (point-pin always wins), but it means a hypothetical
multi-position predicate-split (which the ranker doesn't even
emit currently — see F-E) would be badly under-counted.

Impact: low for E2, medium for E3 if predicate-split becomes a
first-class probe class.

Mitigation: for a single-position predicate-split with `m` numeric
candidates and an ABSENT possibility, score as `log2(m+1)` capped at
`log2(|free|)` (the all-info upper bound).

### F-E (low) — No probe class targets multiple positions

The ranker emits per-position probes. A real predicate read like
`('range','v',0,1000)` could resolve N positions simultaneously,
yielding up to `sum(log2(|free_i|))` bits. This is invisible to the
ranker. Not a bug for E2 (per-position is the simple lower bound) but
limits efficacy for E3 where one well-chosen multi-position probe
could outperform N point-pins.

### F-F (low) — `well_calibrated` text in demo

`scripts/h14a_probe_ranker_demo.py:158` defines:
```
well_calibrated = (est <= actual + 0.05) and (est >= 0.5 * actual)
```
This allows `est > actual` (up to actual+0.05) but still prints the
phrase "well-calibrated lower bound". When `est > actual`, it isn't a
lower bound. Wording bug only — the demo never hits this branch
because the only test case has est=1.0 < actual=1.585.

### F-G (low) — Median selection for predicate-split is upper-median

`numeric[len(numeric)//2]` picks the upper-median. With `('lt','v',X)`,
the split is `{<X}` vs `{≥X}`. For odd `m`, this is asymmetric:

- `[1,2,3]` median 2: lt-2 → `{1}` vs `{2,3}` (1:2 split, ~0.918 bits
  achievable, cap 1.0 still binds).
- `[1,2,3,4,5]` median 3: lt-3 → `{1,2}` vs `{3,4,5}` (2:3, ~0.971 bits).

Closer to even than ideal, doesn't break ranking. Could be fixed by
using `numeric[(len(numeric)-1)//2 + 1]` for `lt` to put the split
between the lower-median and the next.

## Mutation tests (detection power)

| Mutation                                         | Expected output change                  | Observed                                         | Pass |
|--------------------------------------------------|-----------------------------------------|--------------------------------------------------|------|
| `_point_pin_info_gain` → 0                       | All point-pin gains = 0                 | All gains = 0; ranks degenerate                  | yes  |
| `_point_pin_info_gain` → random.random()*5      | Random ranking on equal-size cases      | Different gains, different ranks                 | yes  |
| `_predicate_split_info_gain` → 99               | predicate-split should outrank pin     | Point-pin still emitted first (insertion order); but predicate-split now > 1.0 | partial — caller would notice gain >1 |
| `propose_probes` → random.shuffle               | Demo top-probe permutes                 | NO observable change (demo top-2 both gain=1.0) | weak detection |

The shuffle-mutation test is weak because the demo's free-set (m=2,
single dimension) gives unique top-1 score. A stronger demo would
include 3 dimensions of varying `m` to make rank-permutation
detectable. **Recommendation: extend the demo's
`case_multiple_free_positions_rank` to use 3 free positions of sizes
{2, 4, 8} so shuffle-mutation has detectable signal.** Note this
exact case requires synthetic `GhostFamily` construction since the
Aphyr range-empty pattern produces only `m=2` per position.

## Edge cases (all pass)

- Fully resolved family → 0 probes (`case_resolved_no_probes`).
- Empty observation (no txs) → 0 probes.
- Only-unresolved family → only `unresolved-point-pin` probes
  (`case_unresolved_handling`).
- `_build_predicate_split_probe` with 1 numeric / only ABSENT → returns
  `None` (correctly skipped).

## F2'/F5' caveat verification

- `experiment_guider.py` references `per_level` only in docstrings, never
  in code. F2' (RC under-count) is genuinely avoided. ✓
- `propose_probes` checks `family.unresolved_versions` separately from
  `free_versions` and emits a distinct `unresolved-point-pin` probe
  class with `gain=0.0`. F5' caveat handled. ✓

## Net recommendation

The in-process ranker layer is sound for the narrow E2 claim. **Sign
off on E2 conditional on F-C being closed (5-line skeleton-extension
helper) and F-A's "lower bound" language being softened to "estimate
under independence assumption" in the docstring/demo print.**

F-B is the load-bearing concern for E3. Before any end-to-end
PG-backed demo claim, the schedule must be refined to provide
snapshot-aligned probing, OR the demo must explicitly measure the
actual narrowing PG yields with the current naïve schedule (which is
likely to be much less than the mock-execute's 1.585 bits).

## Constraints honored

- All mutations were in-process (monkey-patching), no file changes.
- `git status` clean (only this red-team report added).
- No commits to the experimenter's branch.
