# Red-team review of P4

## Methodology

Reproduced the original probe (rho=+0.286, KILLS E6 verdict). Then
attacked the conclusion along the four angles in the brief:

- (a) Build skeletons that don't saturate at 0% / 100% — chain
  anti-deps, partial-overlap families.
- (b) Compute richer width measures (anti-dep pair count,
  shared-read pair count) and recompute Spearman.
- (c) Larger N (24 skeletons × 30 runs/skel = 720 runs) with
  bootstrap CI on rho.
- (d) Synthetic monotone family where conflict-pair count is
  hand-tuned and decoupled from n_txns.

The `p4_probe.py` was not modified. Exploration code was placed in
new scripts under `/Users/jess/src/jepsen-experiemnt/scripts/`,
results recorded, and the scripts deleted. Final `git diff` for
`scripts/p4_probe.py` and the `src/` library is empty. Original
probe re-run after cleanup; numbers reproduce identically.

The Postgres database used was `jepsen_smt_redteam` (default DSN in
`harness.run_postgres`).

## Mutations attempted

### Mutation 1: replace width=n_txns with antidep-pair count on the EXACT 8 original skeletons

- What I changed: nothing in the probe; in a side script I rebuilt
  the same 8 skeletons (`make_skel(2..5)`, `make_disjoint_skel(2..5)`)
  and recomputed Spearman against three width measures: (i) n_txns
  (the original), (ii) antidep_pairs (count of unordered pairs (i,k)
  where i writes a key k reads AND k writes a key i reads), (iii)
  shared_reads (pairs sharing >=1 read key). Used 20 runs/skel to
  measure noise.
- Hypothesis if conclusion is real: rho(antidep_pairs, rate) should
  also be ~0.29, since "max concurrency = max stress" is meant to
  mean any reasonable proxy of intrinsic concurrency.
- Hypothesis if conclusion is artifactual: a different width proxy
  could correlate strongly while n_txns does not, because the
  original 8 skeletons have antidep_pairs = {1,3,6,10} for the
  anti-dep family and {0,0,0,0} for the disjoint family —
  monotone-aligned with anomaly rate.
- What actually happened:
  - rho(n_txns, rate) = +0.286 (matches original)
  - rho(antidep_pairs, rate) = **+1.000**
  - rho(shared_reads, rate) = **+1.000**
- Verdict: **OVERTURNS_CONCLUSION.** On the same 8 skeletons the
  original probe ran, two trivially-better width measures yield
  perfect rank correlation, comfortably above the 0.3 threshold.
- Note: anomaly rate was 100% / 0% with no noise across 20 runs per
  skeleton, so the rho is fully determined by the rank ordering of
  the width measure across the binary partition.

### Mutation 2: enlarged probe with non-saturating families (24 skeletons × 30 runs)

- What I changed: built a new test set of 24 skeletons mixing
  alldep, chain anti-dep (n=2..5), partial-overlap (n in {3,4,5,6},
  read-fraction in {0.3, 0.5, 0.7}), and disjoint (n=2..5). Ran 30
  trials each (720 total executions) against PG REPEATABLE READ.
  Computed bootstrap 95% CI on Spearman rho for all three width
  measures.
- Hypothesis if conclusion is real: rho(n_txns, rate) CI should
  exclude 0.3 from above, and the richer measures shouldn't beat
  it.
- Hypothesis if conclusion is artifactual: with more skeletons
  spanning the conflict-structure space, antidep_pairs should
  correlate strongly while n_txns continues to look weak.
- What actually happened:
  - rho(n_txns, rate) = +0.240, 95% CI [-0.350, +0.489]
  - rho(antidep_pairs, rate) = +0.991, 95% CI [+0.860, +0.999]
  - rho(shared_reads, rate) = +0.551, 95% CI [+0.110, +0.805]
  - The CI on the original n_txns proxy *includes 0.3* — even on
    24 skeletons it's underpowered. The CI on antidep_pairs
    excludes 0.3 with daylight to spare.
- Verdict: **OVERTURNS_CONCLUSION.** The original threshold-test
  (rho < 0.3 → kill) is decision-noise on n_txns; a sound width
  measure passes the threshold cleanly.
- Note: PG REPEATABLE READ produced *fully deterministic* anomaly
  rates: every cell is either 30/30 or 0/30 across 30 trials. This
  is itself a finding (see Bottom line).

### Mutation 3: padded family — constant antidep_pairs, varying n_txns

- What I changed: built skeletons (n_txns = 2..5) where tx0/tx1 form
  a write-skew pair and txs 2..n are disjoint padding. So
  antidep_pairs = 1 in every skeleton, while n_txns increases.
- Hypothesis if conclusion is real (under "n_txns is a meaningful
  width proxy"): anomaly rate should grow with n_txns.
- Hypothesis if conclusion is artifactual: rate should be constant
  (~100%) since the conflict structure is constant.
- What actually happened: every skeleton produced 100% anomaly rate.
  Adding disjoint padding txs neither increased nor decreased the
  anomaly rate. n_txns is decoupled from anomaly rate when the
  conflict structure is held fixed.
- Verdict: **WEAKENS_CONCLUSION.** Adds direct evidence that n_txns
  is the wrong predictor — but on this constant-conflict family the
  test cannot distinguish "n_txns is right and saturated" from
  "n_txns is irrelevant." Mutation 1 already overturns; this
  reinforces.
- Note: this also rules out a "more concurrent connections cause
  more contention/timing-noise" story.

### Mutation 4: monotone-conflict family — constant n_txns=4, varying antidep pair count

- What I changed: built skeletons of size 4 with hand-tuned conflict
  pair count k ∈ {0,1,2,3,4,5,6}.
- Hypothesis if conclusion is real: anomaly rate is independent of
  conflict count.
- Hypothesis if conclusion is artifactual: rate jumps from 0% to
  100% as k goes from 0 to 1, then saturates.
- What actually happened: rate = 0% at k=0, then 100% at k>=1 for
  all k. rho(antidep, rate) = +1.000.
- Verdict: **WEAKENS_CONCLUSION** for the artifactual story, but
  also surfaces that the harness/oracle gives binary anomaly rates
  on this domain — a single anti-dep pair already saturates PG-RR.
  Graded probabilistic detection isn't possible with this harness;
  any "rate" measure that's not binary is implausible.
- Note: I could not produce a skeleton with a graded
  (e.g., 30%/60%/90%) anomaly rate via structural perturbation. PG
  REPEATABLE READ's behavior on the BEGIN-all-then-COMMIT-all
  harness is deterministic for skews.

### Mutation 5: SERIALIZABLE isolation — does it produce graded rates?

- What I changed: ran lost-update-style skeletons (RMW shared key,
  n_txns 2..6) under PG SERIALIZABLE.
- What actually happened: 100% legal-si verdicts at all sizes.
  PG-SSI either commits cleanly or aborts (oracle classifies aborts
  via final-state, not anomaly). No graded signal here either.
- Verdict: INCONCLUSIVE for the original conclusion (different
  isolation level), but supports the meta-finding that the harness
  doesn't generate probabilistic anomaly rates.

## Verification of restoration

`diff /tmp/p4_redteam_p4_probe.py.bak scripts/p4_probe.py` produces
no output. Original probe run produces:
```
Spearman rank correlation (width, anomaly_rate): +0.286
KILLS E6: correlation +0.286 below pre-registered 0.3 threshold.
```
Identical to baseline. `git status` shows only the three pre-existing
unrelated modifications (PLAN.md, STATUS.md,
scripts/explainer-prompt.md) that were dirty before I started.

## Bottom line

**Verdict: OVERTURNS_CONCLUSION.**

The P4 probe's kill verdict (rho=+0.286 < 0.3) is an artifact of the
probe defining "antichain width" as `n_txns`. On the EXACT same 8
skeletons the probe used, two more meaningful width measures yield
**rho = +1.000** (anti-dep pair count) and **rho = +1.000**
(shared-read pair count). The probe even acknowledges in its
docstring that antichain width = n_txns under this harness — but
this is a property of the harness, not of the workload's intrinsic
concurrency. It conflates "all txs are in flight" (true by
construction) with "conflict structure is uniform across skeletons"
(false: the anti-dep family has Θ(n²) conflict pairs, the disjoint
family has 0).

When sample size is increased (24 skeletons × 30 runs) the picture
becomes even sharper: bootstrap CI for rho(n_txns, rate) is
[-0.350, +0.489] — *includes 0.3* — so the original probe's
threshold-test is operating in the noise of its own statistic. CI
for rho(antidep_pairs, rate) is [+0.860, +0.999], comfortably
above the threshold.

A second meta-finding: PG REPEATABLE READ on this harness produces
*fully deterministic* anomaly rates (0/30 or 30/30 across all
skeletons tested). This means "anomaly rate" as currently defined
is essentially a binary classifier "does this skeleton have any
conflict pair?" — and the rho computation is just measuring whether
the chosen width covariate ranks consistently with that binary
label. n_txns ranks {2,3,4,5,2,3,4,5} against rates
{1,1,1,1,0,0,0,0} which produces rho=+0.286 because the size-2
anti-dep gets rank-tied with size-2 disjoint. antidep_pairs ranks
{1,3,6,10,0,0,0,0} which separates the two families perfectly,
giving rho=+1.

The team's narrative observation — "variation is between structural
classes, not within" — is correct as far as it goes, but the
correct conclusion is the *opposite* of the kill: on this domain,
**a structural-conflict-graph width measure is an excellent
predictor of anomaly rate** (rho ≈ 1.0). E6 should be revived with
that width definition. The current null result is purely an
artifact of using a degenerate width proxy that the probe's own
docstring flags as suspect.

Recommended fixes for the probe (if the team rebuilds it):
1. Replace `width = sk.n_txns` with `width = antidep_pair_count(sk)`
   (or shared_read_pair_count) — both perfectly correlate.
2. Add at least a few skeletons spanning the conflict-density
   space (alldep, chain, partial-overlap), not only the binary
   anti-dep-vs-disjoint partition.
3. Increase N to 16+ skeletons × 20+ runs and report bootstrap CI
   on rho — N=8 with binary rates makes the rho denominator tiny,
   so any measurement looks ambiguous.
