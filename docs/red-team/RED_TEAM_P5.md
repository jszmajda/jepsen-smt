# Red-team review of P5

**Verdict:** WEAKENS_CONCLUSION. Soundness of the class survives. The 8%
pruning rate does NOT survive any plausible parameter change — the rate
collapses to ~0% as soon as you have >2 transactions or >4 ops/tx. The
"run cost" baseline used in the probe (~1ms) is also off by ~300x from
the actual SUT cost the campaign pays in practice (~238ms avg against
Postgres in `runs/e1/`). The probe's framing therefore both *underclaims*
the savings (compared against the wrong, in-process Z3 baseline) and
*overclaims* the population-level rate (only valid for the toy 2-tx /
2-4 ops / n_keys=3 generator). Pruning is real for the toy parameter
range; the conclusion as stated does not generalize.

## Methodology

For each mutation I built a standalone analysis script under `/tmp/` —
the original `scripts/p5_probe.py` was never edited. After all mutations
I re-ran the original probe (`-n 200 --seed 42`) and confirmed the
original numbers reproduce: 16/200 = 8.0% in class, ~0.0004ms classify,
~1ms run-cost baseline, "Net savings ~0.08ms per candidate." `git diff`
N/A (no .git directory in repo root from this agent's perspective; no
files modified).

Scripts written:
- `/tmp/p5_mutA_random_class_z3verify.py`
- `/tmp/p5_mutB_param_sweep.py`
- `/tmp/p5_mutD_counterexample.py`
- `/tmp/p5_mutE_classify_scaling.py`

## Mutations attempted

### Mutation A: Z3-verify random class members are zero-anomaly
- **What I changed:** Drew 50 *random* (not hand-built) skeletons that
  fall in the disjoint-keys class and Z3-checked each for SAT against
  both `write_skew` and `g2_item`.
- **Hypothesis if conclusion is real:** All 50 are unsat → class is sound.
- **Hypothesis if conclusion is artifactual:** At least one SAT → class
  is unsound and the probe's two hand-picked skeletons hid it.
- **What actually happened:** ok=50, fail=0, unknown=0. Class is sound
  for the two anomalies the probe checks.
- **Verdict:** SUPPORTS_CONCLUSION (on this axis).
- **Note:** I dug into *why* — `write_skew(enc)` and `g2_item(enc)` in
  `src/jepsen_smt/model.py` enumerate clauses based on key intersections
  between read/write sets and short-circuit to `BoolVal(False)` when no
  keys are shared. Soundness is structural, not empirical.

### Mutation A': probe verifies fewer anomalies than the oracle detects
- **What I checked:** The probe's `verify_class_is_zero_anomaly` only
  loops over `(write_skew, g2_item)`. The oracle in `src/jepsen_smt/
  oracle.py` detects 4 anomalies (write-skew, g2-item, lost-update,
  g1a-aborted-read) plus declares 2 more in the `Verdict` enum
  (read-skew, long-fork) without implementing them.
- **Hypothesis if conclusion is real:** All oracle-detected anomalies
  also need shared keys, so disjoint-keys excludes them too.
- **What actually happened:** Confirmed by reading the detector code:
  `_detect_lost_update` requires `rw_keys_i & rw_keys_k`,
  `_detect_g1a_aborted_read` requires reader and aborted writer to share
  a key. All structurally excluded by disjoint-keys.
- **Verdict:** SUPPORTS_CONCLUSION but the probe's verification is
  *narrower than the oracle*. If a future contributor adds a real
  detector for `read-skew` or `long-fork` (which fundamentally CAN
  manifest across multiple keys and don't require pairwise key sharing
  the way write-skew does), this assumption silently breaks. The probe
  should iterate over the union of oracle-detected anomalies, not just
  the two pre-listed predicates.
- **Note:** WEAKENS_CONCLUSION on robustness grounds: the probe asserts
  "two hand-built representatives Z3-verified" but doesn't pin the class
  guarantee to the oracle's actual anomaly set.

### Mutation B: 8% rate is fragile to generator parameters
- **What I changed:** Re-ran the prune-rate measurement at varying
  `n_keys`, `ops_per_tx`, and `n_txns` (2000 skeletons each).
- **Hypothesis if conclusion is real:** Rate stays above 5% across a
  reasonable range of parameters.
- **Hypothesis if conclusion is artifactual:** Rate is a coincidence of
  the toy (2-tx / 2-4 ops / 3 keys) generator and collapses elsewhere.
- **What actually happened:**
  - n_keys sweep (2-tx / 2-4 ops): 4.8% (n_keys=2) → 64.4% (n_keys=20).
    Counter to the brief's prompt: at *larger* n_keys the rate goes UP
    because more keys → more chances of disjoint draws.
  - ops_per_tx sweep (n_keys=3, n_txns=2): 8.9% at (2-4) → 0.1% at
    (6-8) → 0.0% at (8-10) and beyond.
  - n_txns sweep (n_keys=3, ops 2-4): 8.9% at 2 → 0.1% at 3 → 0.0%
    from 4 onward.
  - Realistic combos: (n_keys=5, n_txns=3, ops 4-6) → **0.0%**.
    (n_keys=10, n_txns=5, ops 4-8) → **0.0%**.
- **Verdict:** WEAKENS_CONCLUSION strongly. The 8% number is an artifact
  of a 2-transaction / 2-4 ops / n_keys=3 generator. Move to anything
  approaching realistic Jepsen-style workloads (3+ transactions, 4+ ops
  per tx) and the disjoint-keys class is essentially empty.
- **Note:** The brief asked specifically about n_keys=5 and n_keys=10;
  in the *exact* configuration described (n_txns=2, ops 2-4) those are
  19.6% and 41.7% respectively. But that's the wrong sensitivity to
  test in isolation — the brittleness is along the n_txns / ops_per_tx
  axes, both of which are far more representative of "real campaigns."

### Mutation C: probe's run-cost baseline is the wrong baseline
- **What I checked:** The probe's "1ms run cost" is the in-process Z3
  SI-encoding build + 2 sat checks. The thing pruning actually saves is
  a real SUT call. I read actual Postgres timings from
  `runs/e1/e1-random-20260425-162009.jsonl` (60 records).
- **Hypothesis if conclusion is real:** Real SUT cost ≥ probe's 1ms.
- **What actually happened:** SUT timings against Postgres:
  avg=238.3ms, median=31.1ms, p90=692.5ms, max=717.8ms.
  E8 KB-passed records (`runs/e8/e8-20260425-185454.jsonl`) all show
  `timing_ms: 0.0` — the actual SUT was not called. So real savings
  per pruned candidate is tens to hundreds of ms, not 0.99ms.
- **Verdict:** WEAKENS_CONCLUSION (on framing) but actually MAKES THE
  ECONOMICS BETTER for E8: *if* you can prune at any nonzero rate, you
  save real SUT time, not microseconds of Z3 work. The problem is the
  probe never quotes the relevant baseline. The "Net savings ~0.07ms
  per candidate" headline number underclaims by ~300x.
- **Note:** The numerical conclusion the probe prints ("~0.07ms per
  candidate") is *wrong-direction misleading*: it makes the gain look
  trivial when the actual gain (vs the SUT cost the campaign would
  have paid) is closer to ~19ms per candidate at the population level
  (8% × 238ms). Combined with mutation B, though, this 8% only holds
  for the toy generator — at realistic n_txns the savings goes to zero
  regardless of which baseline you use.

### Mutation D: try to construct a counterexample
- **What I changed:** Built 6 disjoint-keys edge-case skeletons (empty
  tx, aborted tx, 3-tx pairwise disjoint, read-only + write-only
  separate, multi-key private, just-abort) and Z3-checked each.
- **Hypothesis if conclusion is real:** All unsat for write_skew and
  g2_item.
- **Hypothesis if conclusion is artifactual:** At least one SAT.
- **What actually happened:** All 12 (6 skeletons × 2 predicates)
  unsat. Inspecting `write_skew(enc)` and `g2_item(enc)` shows they
  build their clause list by intersecting tx key sets — when keys are
  pairwise disjoint, the `for i, k` loop emits zero clauses and the
  predicate collapses to `z3.BoolVal(False)`. Soundness is built into
  the predicate generator.
- **Verdict:** SUPPORTS_CONCLUSION. No counterexample was found, and
  the structural argument explains why one cannot exist *for these two
  predicates*. (Same caveat as Mutation A': only valid until someone
  adds an anomaly that doesn't require shared keys.)

### Mutation E: per-candidate classify cost at realistic skeleton sizes
- **What I changed:** Measured `in_disjoint_keys_class` cost as
  skeleton size scales (n_txns 2-20, ops up to 30, n_keys up to 50,
  2000 skeletons each).
- **Hypothesis if conclusion is real:** Classify cost stays well below
  run cost across all sizes.
- **Hypothesis if conclusion is artifactual:** Classify cost grows
  faster than run cost at realistic sizes.
- **What actually happened:** Classify cost ranges from 0.34us at the
  toy size to 15us at the largest tested size. Linear-ish in skeleton
  size but absolutely tiny — never threatens any plausible run cost.
  However, the *fraction* in class drops from 8.9% at the toy size to
  0% at every realistic size (matches Mutation B).
- **Verdict:** SUPPORTS_CONCLUSION on the cost axis (classify is
  always cheap) but WEAKENS_CONCLUSION on the *value* axis: at
  realistic skeleton sizes you're paying 1-15us per candidate to find
  zero things to prune.

## Bottom line

**WEAKENS_CONCLUSION.**

The narrow-soundness claim ("disjoint-keys class is genuinely
zero-anomaly under the probe's two anomaly predicates") survives
unmolested — both empirically (50 random class members all unsat) and
structurally (the predicate generators short-circuit to `BoolVal(False)`
on disjoint keys). The classification cost survives at all reasonable
skeleton sizes.

But two parts of the probe's framing do not survive:

1. **The 8% pruning rate is an artifact of the toy generator.**
   Move from 2 transactions to 3+, or from 2-4 ops/tx to 4-6+, and the
   rate collapses to ~0%. The probe never sweeps these parameters and
   never declares its result conditional on `n_txns=2 / ops=(2,4) /
   n_keys=3`. Stated as written, the 8% number does not generalize and
   the "kill threshold" of 5% is broken in any realistic configuration.

2. **The 1ms "run cost" baseline is wrong** — the actual cost the
   campaign pays per candidate is ~31-238ms against Postgres (per
   real run records in `runs/e1/`). The "0.07ms savings per candidate"
   headline number is the wrong number by ~300x in the dimension it's
   trying to measure.

These two errors partly cancel: the probe overclaims the rate (8% in
realistic settings is more like 0%) and underclaims the per-prune saving
(~31ms+ in real SUT time, not ~1ms). The net conclusion you should
take away is: *the disjoint-keys class alone is too narrow to prune
appreciable fractions of any realistic random campaign, but for the
candidates it does prune the savings is meaningful.* E8 needs more
classes than just disjoint-keys — the probe's "PASSES" verdict relies
on a parameter regime that no real campaign would use.

**Recommended actions before E8 ships:**
- Re-run P5 at `n_txns ∈ {2, 3, 4}` and `ops_per_tx ∈ {(2,4), (4,6),
  (6,8)}` and report the rate matrix, not a single 8% number.
- Re-frame "run cost" against an actual SUT call (use timing data from
  `runs/e1/`), not against an in-process Z3 call.
- Iterate `verify_class_is_zero_anomaly` over the oracle's full
  detector set, not just two predicates, and add a regression hook so
  any new anomaly added to `oracle.py` triggers a re-verification.
