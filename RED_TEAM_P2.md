# Red-team review of P2

## Methodology
P2 is a NULL conclusion, so my primary job per the prompt was injection-testing
the infrastructure. I (a) generated 7 alternative skeletons of varying shape
and re-ran the three-solver comparison, (b) swept Z3/cvc5/Yices random seeds on
the canonical skeleton, and (c) probed the cvc5 re-encoding for fidelity vs.
the Z3 reference encoding by injecting a known-UNSAT constraint and by running
a skeleton where `write_skew()` should be vacuously False. The probe script and
encoding library were never edited; all variants ran in `/tmp/`.

## Mutations attempted

### Mutation A: skeleton variation (7 cases)
- **What I changed:** Built 7 skeletons (canonical, +independent 3rd tx, 3-tx chain, two parallel skew pairs, 2-tx with extra reads, 2-tx asymmetric, 2-tx with padded keyspace) and ran each through Z3/cvc5/Yices.
- **Hypothesis if conclusion is real:** Most skeletons should converge (1/3 distinct sig) like the canonical; "no diversity for E2 to exploit" generalizes.
- **Hypothesis if conclusion is artifactual:** Several skeletons should diverge; canonical is a corner case.
- **What actually happened:** **4 of 7 diverged.**
  - `canonical-2tx`: 1/3 (converge) — matches the team's finding.
  - `3tx-independent-add`: 1/3 (converge).
  - `3tx-chain`: only cvc5 returned sat; Z3 and Yices unsat (this is a separate fidelity bug, see E2).
  - `4tx-two-skew-pairs`: **3/3 distinct signatures.** Yices found a model with `rf_1_1 = 0` (tx 1 reads tx 0's write of key 1) — Z3/cvc5 picked `-1` (initial). Z3 picked a non-monotone start order `[3,2,0,1]`, cvc5 picked lexicographic `[0,1,2,3]`.
  - `2tx-extra-reads`: 2/3 (Z3 reverses start order).
  - `2tx-asymmetric`: 2/3.
  - `2tx-bigkeys` (n_keys=8 but only 2 actually used): 2/3 — same skeleton shape as canonical with a wider key budget, and yet Z3 picks `start=[1,0]/commit=[3,2]` while cvc5/Yices stick with forward order.
- **Verdict:** **WEAKENS_CONCLUSION** (strongly).
- **Note:** The "all three converge" finding doesn't generalize past trivial 2-tx symmetric cases; the moment you add a second skew pair you get 3/3 distinct sigs including a *different read-from witness*.

### Mutation B: same as A — covered by 7-skeleton sweep above.

### Mutation C: signature-suppression check
- **What I changed:** Read `model_signature()` in `scripts/p2_probe.py:195` rather than mutating it.
- **Hypothesis if conclusion is real:** Signature should preserve meaningful axes (commit order, start order, full reads-from).
- **Hypothesis if conclusion is artifactual:** Signature collapses too aggressively (e.g. only commit order).
- **What actually happened:** Signature returns `(commit_order_tuple, start_order_tuple, sorted_rf_items)`. It throws away absolute timestamps but preserves both orders and the full read-from map. It is *not* hiding diversity — Mutation A shows real divergences (different read-from values, different start-orders) flowing through it cleanly.
- **Verdict:** SUPPORTS_CONCLUSION (signature is fine).
- **Note:** This is the one place the test infrastructure is honest.

### Mutation D: random-seed sweep on canonical skeleton
- **What I changed:** Set `:random-seed N` for Yices via SMT-LIB option, `random_seed` on Z3 solver, `seed` on cvc5; tried seeds {0,1,7,13,42,100,999,31337}.
- **Hypothesis if conclusion is real:** Models structurally identical across seeds — convergence is encoding-forced.
- **Hypothesis if conclusion is artifactual:** Changing seed reveals previously-hidden alternate models.
- **What actually happened:** Across 8 seeds on the canonical skeleton:
  - Z3 produced **4 distinct signatures** (commit-orders `(0,1)` and `(1,0)`, start-orders `(0,1)` and `(1,0)` in different combinations).
  - cvc5 produced **1 distinct signature** (locked to lex-smallest).
  - Yices produced **2 distinct signatures**.
  - Per-seed inter-solver distinct count: 1 at seed 0/7/100/999, **2 at seeds 1/13/42/31337** — i.e. 4/8 seeds show inter-solver divergence even on the canonical skeleton.
- **Verdict:** **OVERTURNS_CONCLUSION** (locally — for the canonical case).
- **Note:** The "convergence" finding at default seeds was partly coincidence. The encoding admits at least 4 structurally distinct models and Z3 will find different ones depending on seed. cvc5 happens to be deterministic on this problem.

### Mutation E: cvc5 fidelity — explicit UNSAT injection
- **What I changed:** Added `commit_0 < start_0` (impossible per `start < commit` already asserted) to all three solvers' problem.
- **Hypothesis if conclusion is real (fidelity holds):** All three return unsat.
- **Hypothesis if fidelity is broken:** One reports sat.
- **What actually happened:** Z3 unsat, cvc5 unsat, Yices unsat. Encodings agree on this manual UNSAT.
- **Verdict:** SUPPORTS_CONCLUSION (for this signal).
- **Note:** A second test (E2 below) found a real fidelity bug.

### Mutation E2: cvc5 fidelity — vacuous-anomaly path
- **What I changed:** Ran a 3-tx chain skeleton where `write_skew(enc)` returns `BoolVal(False)` because no pair satisfies the predicate's pairwise conditions.
- **Hypothesis if cvc5 encoding is faithful:** cvc5 returns unsat (matches Z3).
- **Hypothesis if cvc5 encoding has a hole:** cvc5 returns sat — i.e. the anomaly requirement was silently dropped.
- **What actually happened:** **Z3 unsat, Yices unsat, cvc5 sat.** Reading `scripts/p2_probe.py:142-143`: when the cvc5 path's `pair_clauses` is empty, no `s.add(...)` is executed at all, so cvc5 is solving the base SI problem with no anomaly requirement. Z3 adds `BoolVal(False)` (correctly unsat).
- **Verdict:** **OVERTURNS_CONCLUSION** for any non-canonical skeleton — cvc5 model in those cases is comparing the wrong problem to Z3/Yices, so any apparent "convergence" is meaningless.
- **Note:** This is a real bug at `scripts/p2_probe.py:142-143`. The fix is `if pair_clauses: s.add(cv.Or(*pair_clauses))` else `s.add(cv.BoolVal(False))`. For the canonical skeleton `pair_clauses` is non-empty, so this bug does not affect the canonical-case verdict directly, but it absolutely affects any extension to a multi-skeleton sweep.

## Bottom line
**Conclusion is overstated and partially artifactual.**

Three independent attacks land:

1. **Skeleton sweep (Mutation A)**: 4/7 alternative skeletons show divergence; one shows **3/3 distinct** signatures including a substantively different read-from witness. The "kill" verdict generalizes from a single corner case (a fully-symmetric 2-tx 2-key problem) to "this domain", and that generalization is wrong.
2. **Seed sweep (Mutation D)**: even on the canonical skeleton, 4/8 seed values produce inter-solver divergence; Z3 alone produces 4 distinct signatures across seeds. Default-seed convergence was partial coincidence, not encoding-forced uniqueness.
3. **cvc5 fidelity (Mutation E2)**: when the anomaly predicate is vacuous, cvc5 silently drops it and reports sat where Z3/Yices report unsat. Any multi-skeleton extension of this probe would have produced spuriously-convergent or spuriously-divergent results in the affected cases.

The canonical-skeleton, default-seed observation that the team made is real, but the *generalization* — "solver portfolio is not a useful axis of variation on this domain" — is unsupported. Solver portfolio E2 should not be killed on this evidence.

## Recommended honest restatement
> "On the canonical 2-transaction, 2-key write-skew skeleton at default solver
> options, Z3, cvc5, and Yices2 happen to return identical structural
> signatures. We have not yet shown that this generalizes. A 7-skeleton sweep
> at default options shows divergence in 4/7 cases including 3/3 distinct
> signatures on a 4-tx two-skew-pairs skeleton. A seed sweep on the canonical
> skeleton produces ≥4 distinct Z3 signatures and 4/8 seeds with inter-solver
> divergence. We therefore cannot conclude that solver portfolio is not a
> useful axis of variation; E2 should proceed, ideally with explicit seed
> randomization and a multi-skeleton corpus.
>
> Separately: the cvc5 re-encoding in `scripts/p2_probe.py` has a fidelity
> bug — when `pair_clauses` is empty (anomaly vacuously False on a given
> skeleton), cvc5 receives no anomaly constraint and returns sat where Z3
> and Yices return unsat. Fix before any multi-skeleton run."

## Reproduction notes
- All variant scripts live under `/tmp/p2_*.py` (not checked in).
- `git diff` is empty; the baseline probe at `scripts/p2_probe.py` was unchanged
  and reproduces the original 1/3-distinct verdict.
