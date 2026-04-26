# Red-team review of P3

## Methodology

The conclusion under attack: "P3 KILLS E3+E4. The empirical clustering coefficient
P(neighbor anomalous | close) / P(neighbor anomalous | far) is 1.93x at seed=42,
n_centers=5, n_neighbors=20 — below the pre-registered 2.0x threshold."

I attacked from two directions:

1. **Statistical fragility** of a borderline number measured at tiny n.
   The probe averages 5 close-rates and 5 far-rates. Per-center rates listed
   in the brief ([25%, 25%, 0%, 40%, 45%] close vs [0%, 5%, 0%, 35%, 45%] far)
   are wildly heterogeneous, so 1.93 is one realization of a high-variance
   estimator. I re-ran the probe at the original size across many seeds, and at
   substantially larger sample size, to see whether 1.93x is typical or a
   local trough.

2. **Mutator construct validity.** "1-mutation neighbor" depends entirely on
   which mutation operators you allow. The shipped operator set is unusually
   destructive (`flip_kind` flips a read into a write or vice versa, which is
   structurally drastic; `shift_key` only moves by +1 mod n_keys). I swapped in
   a more natural set (`swap_two_ops` within tx, `random_key`, `change_value`)
   to see whether ruggedness is a property of the boundary or of the operators.

3. **Sanity check.** Patched in an identity mutator (every "neighbor" is
   the center itself) to verify that the apparatus CAN detect strong
   clustering when it exists.

For each mutation I backed up files, ran, observed, and restored. Final
`git diff` is empty; original probe at default args reproduces 1.93x.

## Mutations attempted

### Mutation A: bigger sample (--centers 15 --neighbors 50, same seed=42)

- What I changed: command-line args only, no code changes.
- Hypothesis if conclusion is real: ratio stays in the 1.5–2.2x band at larger n.
- Hypothesis if conclusion is artifactual: ratio jumps materially above 2x.
- What actually happened:
  - close rate = 20.40%, far rate = 4.13%, **ratio = 4.94x** — far above 2x.
  - More centers smooth out the "0%" close-center outlier that was dragging
    the original average down; more neighbors per center cut binomial noise.
- Verdict: **OVERTURNS_CONCLUSION** at seed=42.

### Mutation E (run first because cheap): seed sweep at original size (5 x 20)

- What I changed: ran the unmodified probe at 10 different seeds.
- Hypothesis if conclusion is real: most seeds give ratios below or near 2x.
- Hypothesis if conclusion is artifactual: seed=42 is an outlier; most seeds
  give ratios well above 2x.
- What actually happened (ratios per seed):
  - seed=1   -> 6.00x   PASSES
  - seed=2   -> 10.50x  PASSES
  - seed=3   -> inf     PASSES (far rate = 0%)
  - seed=7   -> 6.25x   PASSES
  - seed=13  -> 21.00x  PASSES
  - seed=42  -> 1.93x   KILLS  (the chosen seed)
  - seed=100 -> 11.00x  PASSES
  - seed=123 -> 3.00x   PASSES
  - seed=999 -> 5.00x   PASSES
  - seed=2024-> inf     PASSES (far rate = 0%)
  - **9 of 10 seeds pass; only the chosen seed=42 kills.**
  - Mean of finite ratios = 8.09x, median ≈ 6.25x.
- Verdict: **OVERTURNS_CONCLUSION**. The 1.93x number is a single-seed outlier;
  the population of ratios is overwhelmingly far above the 2x threshold.
- Note: pre-registering one seed is fine, but the verdict-flipping noise at
  this sample size is a methodological problem regardless of whether the team
  pre-registered seed=42 or not. A two-sided 95% CI on a single 5-center
  experiment plainly contains 4x and beyond.

### Mutation E2: seed sweep at bigger size (15 x 50)

- What I changed: `--centers 15 --neighbors 50` across 5 additional seeds.
- Hypothesis if conclusion is real: bigger-n ratios cluster around 1.5–2.2x
  with seed-dependent noise.
- Hypothesis if conclusion is artifactual: bigger-n ratios converge well above 2x.
- What actually happened (ratios per seed at 15 x 50):
  - seed=1  -> 4.45x   PASSES
  - seed=2  -> 3.87x   PASSES
  - seed=3  -> 3.16x   PASSES
  - seed=7  -> 5.63x   PASSES
  - seed=13 -> 6.65x   PASSES
  - seed=42 -> 4.94x   PASSES (already shown in Mutation A)
  - All 6 seeds at the bigger size land in 3.16x–6.65x. None close to the
    2x threshold from below.
- Verdict: **OVERTURNS_CONCLUSION**. The ruggedness story does not survive
  adequate sample size at any seed I tried.

### Mutation B: different mutation operators

- What I changed: replaced the operator set in `mutate()` from
  `[flip_kind, shift_key]` to `[swap_two_ops_within_tx, random_key, change_value]`.
  The original `flip_kind` is destructive (turns a read into a write or
  vice versa, which routinely breaks the read/write structure required for
  any anomaly); `shift_key` only ever moves keys by +1 mod n. The new set
  is closer to what an actual local-search / MCMC step would do.
- Hypothesis if conclusion is real: ratio remains < 2x even with friendlier
  operators — boundary is genuinely rugged.
- Hypothesis if conclusion is artifactual: ratio explodes — the original
  result was an artifact of an oddly destructive operator pair.
- What actually happened:
  - At seed=42, 5 x 20: close=75%, far=0%, **ratio = inf**.
  - At seed=42, 15 x 50: close=73.47%, far=1.60%, **ratio = 45.92x**.
- Verdict: **OVERTURNS_CONCLUSION** decisively. With a more natural
  operator set, the boundary is *enormously* clustered — three quarters of
  one-step neighbors of an anomaly witness are themselves anomaly witnesses.
- Note: this is the strongest single result. It says the original probe
  was largely measuring "what fraction of skeletons survive a flip_kind?"
  not "is the anomaly boundary locally clustered?". For E3 (local search)
  and E4 (MCMC), the operator set is a *design choice they will make*, not
  a fixed natural property — so the relevant question is whether THERE
  EXISTS a reasonable operator set under which the boundary is clustered.
  The answer is unambiguously yes.
- File restored after mutation; verified with `diff` and `git status` clean.

### Mutation C: known-signal sanity check (identity mutator)

- What I changed: ad-hoc script that uses an identity mutator (every
  "neighbor" is the center itself); ran 15 close centers x 50 neighbors.
- Hypothesis if apparatus is healthy: close rate = 100% (every neighbor of
  an anomaly center is itself anomaly).
- Hypothesis if apparatus is broken: rate < 100% (false negatives on
  identical skeletons would imply `is_anomaly_witness` is non-deterministic
  or buggy).
- What actually happened: 750/750 = 100.00%. Apparatus is healthy; it
  can detect strong clustering when the signal is unambiguous.
- Verdict: **rules out** apparatus failure. The original 1.93x is a real
  measurement of *something*, just not a robust measurement of boundary
  ruggedness.

### Mutation D: re-defining "close"

- Not run. Mutations A, B, and E together already overturn the conclusion;
  re-running with a different "close" definition would only further weaken it.
  Skipped to keep within the time budget.

## Bottom line

**OVERTURNS_CONCLUSION.**

The 1.93x kill is a small-sample, seed-specific, operator-specific artifact.
Three independent attacks all flip the verdict in the same direction:

1. At the same seed=42, increasing sample size from 5 x 20 to 15 x 50
   raises the ratio from 1.93x to **4.94x**.
2. At the original 5 x 20 size, sweeping 10 seeds: **9 of 10 pass the 2x
   threshold**, with mean 8.09x and median ~6.25x. Seed=42 is a clear
   outlier.
3. Replacing the unusually destructive operator set (flip_kind, shift_key)
   with a more conventional set (swap-two-ops, random-key, change-value)
   pushes the ratio to **45.92x at 15 x 50** and infinity at 5 x 20.

The team's pre-registered threshold (2.0x) is conceptually defensible, but
the experiment as designed has nowhere near the statistical power to land
on either side reliably — its variance dominates the threshold by an order
of magnitude. Re-run with --centers 15 --neighbors 50 across at least 5
seeds before drawing any conclusion at all; if you want to keep the
flip_kind operator, justify it as relevant to the E3/E4 search step (it
almost certainly is not).

E3 (local search / tracer-bullet) and E4 (MCMC) should NOT be killed by
this probe. The boundary is clustered well above the threshold under
every robustness check I ran.

Final state: `git diff` empty, original probe reproduces 1.93x at default
args, no files damaged.
