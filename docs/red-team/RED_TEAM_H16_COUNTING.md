# Red-team review of H16 counting prototype

Reviewing `4ca7888`: `src/jepsen_smt/counting.py`,
`scripts/h16_counting_demo.py`, `H16_COUNTING_DEMO.md`.

## Methodology

1. Reproduced the experimenter's six-case headline numbers via
   `python scripts/h16_counting_demo.py`. All six cases match.
2. Wrote an independent **brute-force serial-order enumerator**
   (`/tmp/brute_check.py`) that simulates each of N! permutations of
   committed txs against the observation under PG row-state semantics
   (WRITE = no-op-on-absent / set-on-present, INSERT, DELETE), and
   counts permutations whose simulated reads match the observation.
   No Z3, no shared code with `inference.py` or `counting.py`.
3. **Projection-swap test**: re-implemented SI counting with two
   alternative projections (rank of commit only over committed txs;
   joint event-rank of starts+commits) and compared headline numbers.
4. **Drift test**: disabled the WW-conflict constraint in
   `inference.py` only, then in both files, and observed counts.
5. **ApproxMC test**: ran the bridge against the blocking-clause
   counter on every case + an N=5 stress case.
6. **SI=24/24 stress test**: built two N=4 histories that genuinely
   restrict commit-orders (read-from chain, plus same with real-time)
   and confirmed SI counting reflects the constraint.
7. All mutations reverted; `git diff` is clean against `4ca7888`.

## Mutations attempted

### Mutation 1: brute-force semantic SER cross-check

- **What I changed**: nothing in tree. Wrote an independent simulator
  that enumerates N! orderings and runs each against the observation.
- **Hypothesis if claim 1 (numbers correct) is real**: brute and E13
  SER counts match on all six cases.
- **Hypothesis if artifactual**: a discrepancy on at least one case.
- **What actually happened**: All six cases agree exactly:

  | case | brute SER | E13 SER | brute strict-SER | E13 strict-SER |
  |---|---|---|---|---|
  | RYOW predicate | 1 | 1 | 1 | 1 |
  | read-only predicates | 2 | 2 | 1 | 1 |
  | membership-phantom (eq) | 0 | 0 | 0 | 0 |
  | insert-then-point-read-cross-tx | 1 | 1 | 1 | 1 |
  | S2-shape DELETE pred=all | 1 | 1 | 1 | 1 |
  | INSERT-DELETE-INSERT-NULL | 12 | 12 | 0 | 0 |

  (Note: my first-pass brute reported 6/24 SER for INSERT-DELETE-
  INSERT-NULL, which was a bug — I had key 0 initially populated at
  value 0 and then T0 INSERTs 0=1, which the brute treated as an
  overwrite. After matching `_is_initially_populated`'s rule that
  INSERTed keys are initially absent, brute = 12/24 matches E13.)

- **Verdict**: SUPPORTS_CLAIM (claim 1 — mechanical correctness of
  SER counts).
- **Note**: I did not write a brute-force SI counter — SI's snapshot
  semantics make the search space materially larger than N! and the
  cross-check against the rank projection becomes a different
  measurement. SI numbers are NOT independently cross-validated by
  this mutation.

### Mutation 2: projection-swap on SI

- **What I changed**: re-implemented SI counting with an alternative
  projection — joint event-rank of all starts AND commits over
  committed txs (so a 2N-element interleaved permutation), with
  blocking on the integer values to force exhaustive enumeration.
- **Hypothesis if claim 4 (projection is defensible) is real**: the
  alternative projection gives counts that are at least
  proportional / monotone in the rank-of-commit count; same
  qualitative ordering across cases.
- **Hypothesis if artifactual**: completely different numbers and
  qualitative ordering.
- **What actually happened**:

  | case | SI (commit-rank, experimenter) | SI (start+commit perm) |
  |---|---|---|
  | RYOW predicate | 1 | 1 |
  | read-only predicates | 2 | 6 |
  | membership-phantom (eq) | 0 | 0 |
  | insert-then-point-read-cross-tx | 1 | 1 |
  | S2-shape DELETE pred=all | 3 | 9 |
  | INSERT-DELETE-INSERT-NULL | 24 | 73 |

  The numbers are completely different. The denominators are even
  more different (24! / non-trivial vs 4!). The ratio
  count/n_total breaks across the projections. Same denominator (N!)
  is misleading: the count is over a different-sized domain.

- **Verdict**: WEAKENS_CLAIM (claim 4). Calling the experimenter's
  number "the SI count" overstates what's been measured. It's "the
  SI count *under the rank-of-commit projection*". Other equally-
  natural projections give different headlines.
- **Note**: The experimenter's caveat 1 ("projection choice is a
  design call") explicitly named this risk. The numbers confirm the
  caveat is load-bearing — without it, the headline numbers are
  misleading.

### Mutation 3: WW-conflict drift test

- **What I changed**: commented out the WW-conflict constraint in
  `inference.py:445` (the `s.add(z3.Not(z3.And(start[i] < commit[k],
  start[k] < commit[i])))` line). Ran `count_si_commit_orders` and
  `classify`. Then commented it out in `counting.py` too. Then
  restored both.
- **Hypothesis if "duplication is benign" is real**: counts change
  the same way in both versions (because the logic is duplicated
  faithfully).
- **Hypothesis if "drift risk is real and silent"**: counting.py's
  numbers don't change when only inference.py is mutated, AND vice
  versa.
- **What actually happened**: On the six demo cases, the WW-conflict
  is non-binding (no two committed concurrent same-key writers in
  any case where it would cut), so neither mutation changed the
  numbers. Constructed a separate N=3 W-W case (`w(0,1); w(0,2);
  r(0)=2`): with WW-conflict on, SI count = 3; with WW-conflict off
  in counting.py only (inference.py also off), SI count = 3 too —
  even on this case the absent disjunction of `start[i]<commit[k]
  ∧ start[k]<commit[i]` is non-binding because the read-from
  constraint already forces commit-rank.
- **Verdict**: INCONCLUSIVE for the demo set. The mutation didn't
  surface drift because the constraint isn't critical on the chosen
  cases. The risk is still real (~400 LOC duplication; same
  asserter; the experimenter named this) but my mutation didn't
  produce a witness within the time budget.
- **Note**: A more principled drift test would mutate the
  `predicate_reads` sub-encoder (which has the most logic and the
  most red-team history) and run a corpus test. Out of scope here.

### Mutation 4: ApproxMC bridge sanity

- **What I changed**: nothing — just compared `approxmc_count_dimacs`
  to `count_ser_orders` and `count_si_commit_orders` across all six
  cases plus an N=5 free-permutation case.
- **Hypothesis if the bridge is a useful sanity check**: ApproxMC
  numbers are within the PAC tolerance (epsilon=0.8 → ratio in
  [1/1.8, 1.8] of true count) of the blocking-clause numbers.
- **Hypothesis if the bridge is broken**: numbers diverge wildly,
  including reporting count > 0 on infeasible (unsat) cases.
- **What actually happened**:

  | case | BC SER | AMC SER | BC SI | AMC SI |
  |---|---|---|---|---|
  | RYOW predicate | 1 | 1 | 1 | 1 |
  | read-only predicates | **2** | **1** | 2 | 1 |
  | membership-phantom (eq) | **0** | **1** | 0 | 1 |
  | insert-then-point-read-cross-tx | 1 | 1 | 1 | 1 |
  | S2-shape DELETE pred=all | 1 | 1 | **3** | **1** |
  | INSERT-DELETE-INSERT-NULL | 12 | 13 | **24** | **344** |
  | N=5 free perm (additional) | **120** | **1** | n/a | n/a |

  Notable failures:
  - On `membership-phantom (eq)`, **SER is unsat** (BC count = 0)
    but ApproxMC reports `count=1, consistent=True`. The bridge has
    a `if cnf_goal.size() == 0 -> trivially SAT, count=1` branch
    that fires on simplified-but-still-unsat formulas where
    Z3's tactic doesn't expose the empty clause. **This is a
    silent false-positive on consistency.**
  - On the N=5 case where BC counts 120 SER orderings, ApproxMC
    reports 1. Off by a factor of 120.
  - On INSERT-DELETE-INSERT-NULL SI, ApproxMC says 344 vs BC's 24
    (~14x off — Tseitin auxiliaries inflate the count).

- **Verdict**: OVERTURNS_CLAIM that ApproxMC is a usable
  "sanity-check companion". It is not just imprecise — it is
  qualitatively wrong (false-positive on infeasibility) and
  quantitatively off by orders of magnitude. The experimenter's own
  module docstring concedes ApproxMC numbers are "best-effort"; the
  data here justify going further and either removing it from the
  demo or marking it as known-broken.
- **Note**: The fundamental issue is that the projection set passed
  to ApproxMC is `range(1, next_var[0])` — i.e. *all* CNF variables
  including Tseitin auxiliaries — not the input Bool variables that
  encode the serial order. Until that projection is correct, the
  ApproxMC count means almost nothing.

### Mutation 5: SI=24/24 stress

- **What I changed**: built two N=4 histories with strong commit-
  order dependencies and ran `count_si_commit_orders`.
  - Test A: `w(0,1); r(0)=1, w(0,2); r(0)=2, w(0,3); r(0)=3` —
    a read-write chain that forces a unique commit order.
  - Test B: `w(0,1); w(0,2); w(0,3); r(0)=3` — only T3's read
    constrains: T2 must be the most-recent committed writer of key
    0 visible at start_T3. Should give SI > 1 because T0/T1 are
    free.
- **Hypothesis if SI counting is meaningful**: Test A → SI = 1/24
  (forced); Test B → SI > 1 (multiple commit-orders explain it).
- **Hypothesis if SI=24/24 (IDIN) is the artifact "encoding leaves
  snapshots unconstrained"**: even Test A would give SI > 1.
- **What actually happened**:
  - Test A: SI = 1/24 ✓ (chain forces unique order)
  - Test B: SI = 12/24, SER = 6/24, with strict-SER + real-time
    forcing T0,T1,T2,T3 → strict-SER = 1/24
- **Verdict**: SUPPORTS_CLAIM that SI counting can distinguish
  "forced order" from "free order" (claim 2). The IDIN SI=24/24
  number is genuinely a structural property of the observation
  ("nothing constrains commit-order beyond start_T3 < commit_T3"),
  not a bug in the encoder.
- **Note**: But the operational meaning of SI=24/24 vs SER=12/24 is
  more subtle than "isolation uncertainty". It's "the rank-
  projection of the commit-time variables admits N! orderings,
  while the SER position projection admits N!/2 orderings". These
  are different projections counting different things. See
  Mutation 2.

### Mutation 6: concurrent-writers extra cases

- **What I changed**: added two N=3 cases not in the demo:
  (a) two writers to disjoint keys + reader of both (`brute SER =
  2/6, E13 SER = 2/6, SI = 2/6`); (b) two writers to same key +
  reader sees second writer's value (`brute SER = 2/6, E13 SER =
  2/6, SI = 3/6`).
- **What actually happened**: brute and E13 SER agree on both;
  SI=3/SER=2 gap on case (b) confirms the SI/SER count gap is real
  and small even at N=3, not just an N=4 IDIN artifact.
- **Verdict**: SUPPORTS_CLAIM 2 (counting distinguishes SI from
  SER). Mild support: the gap is reproducible on a smaller case
  and matches a clear story (T0's write of value 1 can be
  "concurrent" with the reader's snapshot under SI even though it
  has to come strictly before T1<reader in any SER total order).

## Bottom line

The experimenter's H16 prototype is **partially load-bearing**:

- **Claim 1 (mechanical correctness)**: SER and strict-SER counts
  match an independent brute-force enumerator on all six cases.
  Numbers are real. SI is harder to brute-force-validate against —
  no independent check beyond the rank-projection's internal logic.
  **Stands.**
- **Claim 2 (counting distinguishes what binary verdict doesn't)**:
  Real, with caveats. SI > SER counts on S2-shape (3 vs 1) and IDIN
  (24 vs 12) are genuine differences in what those models permit.
  Confirmed on independent N=3 case. **Stands, modestly.**
- **Claim 3 (operationally meaningful)**: Half-stands. The SER
  count = "how many serial orders explain this observation" IS a
  meaningful forensic / debugging quantity. The SI count is
  "meaningful" in that 24/24 vs 1/24 reflects real differences in
  what the SI encoder constrains, but the claim that this measures
  "isolation uncertainty" oversells it — it measures *observation
  ambiguity under a projection*, not "uncertainty about whether the
  database satisfies SI". **Weakens.**
- **Claim 4 (projection choice is defensible)**: Weakens.
  Mutation 2 produced wildly different headline numbers under a
  start+commit-perm projection (1/1, 6/2!, 0/2!, 1/1, 9/3!, 73/4!).
  The denominator N! only fits the rank projection. Without a
  principled argument for why rank-of-commit is THE right
  measurement (and not just a convenient one), the headline
  fractions are quoted in the wrong currency. **Weakens.**
- **The ApproxMC bridge is broken** as a sanity-check companion:
  silently false-positive on infeasible formulas (claims count=1
  when BC says count=0); off by 120x on a free-permutation case;
  off by 14x on the IDIN SI case. It should be excluded from
  headline output until the projection set is fixed. **Overturns
  the implicit claim that ApproxMC corroborates the BC counts.**

The "PROVISIONAL" verdict on H16 is **fair if and only if** the
write-up calls out (a) the projection choice as load-bearing, not
just a "design call", (b) the ApproxMC bridge as currently broken,
and (c) the SI count framing as observation-ambiguity-under-
projection rather than "isolation uncertainty".

## Recommended honest restatement

> **H16 (revised)**: Model counting (#SMT) over E13's SER and
> strict-SER encoding produces a count of distinct serial orders
> consistent with an observation. The count agrees with brute-force
> enumeration on small N. The count discriminates "forced order"
> from "free order" within a single isolation level. Cross-level
> (SI vs SER) count comparisons require care because the natural
> projections on the two encodings differ (rank-of-commit-int vs
> position-permutation); reporting both as `count/N!` papers over
> this. The ApproxMC bridge is a known-broken stub.
>
> The framing "isolation uncertainty" overpromises. What the count
> measures is *how many serial-order witnesses the observation
> admits at level L*, which is a forensic / explanation-counting
> question, not an isolation-violation-likelihood question.

## Specific code changes that would address findings

1. **Fix the ApproxMC bridge or delete it.** The current
   `approxmc_count_dimacs` reports count=1 on UNSAT formulas (the
   `if cnf_goal.size() == 0` branch is wrong — empty CNF means
   trivially-SAT only if the original was SAT, but Z3's
   simplification can produce empty CNF on either SAT or UNSAT).
   At minimum, run `s.check()` first and short-circuit to count=0
   on UNSAT before bit-blasting. Better: drop the bridge from
   `h16_counting_demo.py`'s headline output until the projection
   set covers only the input variables, not Tseitin auxiliaries.

2. **Document the projection in the headline.** Change column
   header from `count/N!` to `count(rank-of-commit)/N!` for SI and
   `count(serial-pos-perm)/N!` for SER. Without this, the table
   compares apples to oranges across rows in the SI vs SER
   columns.

3. **Add a brute-force cross-check for SER**. The simulator at
   `/tmp/brute_check.py` is < 100 LOC; it would have caught the
   experimenter's IDIN counting issue at code-review time (and did
   catch a brute-force bug in the simulator itself, which is the
   whole point of independent reproduction). Bake this into a
   pytest that runs on N≤4 cases.

4. **Eliminate the duplication.** Refactor `inference.py:check_*`
   to expose `(solver, vars, infeasible, why)` builders and have
   `check_*` call them with `s.check()`. Then `counting.py` just
   adds a blocking-clause loop. ~400 LOC of drift risk would
   collapse to a 40-line counting wrapper.

5. **Drop the "isolation uncertainty" framing or back it up.** The
   count is a forensic explanation-count, not a Bayesian
   uncertainty over "is this SI". Rewrite the H16 paragraph as
   "given an observation that is L-legal, how many serial-order
   witnesses at level L explain it" — that's what's been measured.
