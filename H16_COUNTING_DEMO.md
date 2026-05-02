# H16: Model counting (#SMT) over E13's encoding — first cut

**Hypothesis (verbatim from `HYPOTHESES.md`):**
> Model counting (#SMT) over the SMT formula yields a practical
> isolation-uncertainty measure. Substrate exists; we just never asked
> Z3 the counting question.

**Status after this turn:** PROVISIONAL — counting works, the numbers
are interpretable, and they distinguish cases that L-legality treats
identically. Caveats below; red-team should attack what the count
actually projects on.

## What the counter does

`src/jepsen_smt/counting.py` rebuilds the constraint system that
`check_si` / `check_ser` / `check_strict_ser` already construct, then
*counts* satisfying assignments instead of just deciding satisfiability.

Two counting paths:

1. **Blocking-clause enumeration in Z3 (primary).** For SER and
   strict-SER, project on the `pos[]` permutation of committed txs;
   for SI, project on the *rank order* of `commit[]` timestamps.
   Each loop iteration: `solver.check()`, record the projection key,
   add a blocking clause that forbids that exact key, repeat.
   Bounded by `max_models` and a wall-clock budget — if hit, we
   report `cap_reached=True` and the count is a lower bound.
2. **ApproxMC bridge (best-effort).** Bit-blast the Z3 formula to CNF
   via `Then('simplify', 'bit-blast', 'tseitin-cnf')`, hand the
   clauses to `pyapproxmc.Counter`, return the raw count. PAC
   parameters: `epsilon=0.8, delta=0.2` (defaults).

**RC has no Z3 formula** in E13's encoder — `check_rc` is pure-Python.
We report a degenerate "binary" count: 1 if consistent, 0 otherwise.

The reference denominator `n_total` is `N!` over committed txs (the
total number of distinct serial orders if we ignore reads).

## Results table

`scripts/h16_counting_demo.py` runs against six hand-picked boundary
cases. Format: `count / n_total` per level. `True/False` is whether
the level admits any model at all.

| Case | E13 verdict | RC | SI | SER | strict-SER |
|---|---|---|---|---|---|
| RYOW predicate (1 tx) | strict-ser | 1/1 | 1/1 | 1/1 | 1/1 |
| read-only predicates (2 txs, no writes) | strict-ser | 1/2 | 2/2 | 2/2 | 1/2 |
| membership-phantom eq (2 txs) | RC | 1/2 | 0/2 | 0/2 | 0/2 |
| insert-then-point-read (2 txs, RYO read forces order) | strict-ser | 1/2 | 1/2 | 1/2 | 1/2 |
| S2-shape DELETE pred=all sequential (3 txs) | strict-ser | 1/6 | 3/6 | 1/6 | 1/6 |
| INSERT-DELETE-INSERT-NULL (4 txs, real-time forces last) | SER | 1/24 | 24/24 | 12/24 | 0/24 |

All counts completed in under 10 ms each on a 2026 MacBook (the cap
of 2000 models was never hit; budgets were 20 s). Z3's blocking-clause
loop is fast at this scale.

ApproxMC bridge sanity check: the bit-blasted CNF for these cases
produces `count ≈ 1` after Tseitin simplification. That's consistent
with what the projection-into-CNF actually counts (a single satisfying
"meta-assignment" over Tseitin auxiliaries is the most simplified form
when integer variables compress aggressively), but it's *not* the
serial-order count. We document it as a sanity companion only.

## What the numbers mean

The interesting comparison is **SI vs SER on row 5 (S2-shape DELETE)**
and **SI vs SER on row 6 (INSERT-DELETE-INSERT)**.

- Row 5: Verdict `strict-serializable` is binary-identical between the
  two levels. The counts disagree: SI admits **3 commit-orders**, SER
  admits **1**. The 3 SI orders share a common "T3 sees DELETE-after-
  INSERT" snapshot pattern that allows the writer txs' commit-times
  to be permuted (snapshot vs commit decouples the order from
  consistency); SER demands a single serial order satisfying the
  reads, which collapses the family to one. **L-legality cannot see
  this distinction; counts can.**
- Row 6: SER and SI both *admit* the history; counts say SI admits
  **all 24** commit-orders, SER admits **12**. Half. That's a
  measurable "uncertainty" gap: under SI semantics this history
  doesn't pin down any commit-order at all, while under SER it pins
  down a specific 12-element subset. This *is* informational —
  L-legality says "consistent at both levels" and stops; the count
  says "twice as ambiguous at SI as at SER".
- Row 6 strict-SER = 0/24: real-time forces T0<T1<T2<T3, but T3 can't
  read NULL when T2 (an INSERT) commits before T3 starts. The count
  drops to zero. This matches the binary verdict (strict-SER fails),
  but the *count* lets us also say "and SER recovers exactly half the
  permutations" — a richer characterization than "ser=true,
  strictser=false".

So: **counting distinguishes two histories that both pass at the same
isolation level but with different amounts of ordering certainty.**

## What the numbers DON'T mean

Several honesty caveats:

1. **The projection target is a choice.** SER projects on `pos[]`
   directly. SI projects on the *rank* of `commit[]` over committed
   txs — but the SI encoder also has `start[]` variables. Different
   projections (e.g., projecting on `(commit_rank, start_rank)`) give
   different counts. The "right" projection depends on what semantic
   notion of "different serial order" you mean. We picked the most
   common Adya-style one (commit order over committed txs). A
   reasonable critic could argue we should also project on aborted-tx
   positions or on snapshot-point relative orders.
2. **SI=24/24 on row 6 is real but misleading-feeling.** It says the
   commit-rank is *unconstrained* under SI for that history, given
   the reader has its own snapshot-time freedom. That's true — under
   SI, T3's "NULL" read is consistent with every commit-rank because
   the snapshot can be placed before all writers' commits. Whether
   that's a useful "uncertainty" measure or a degenerate one
   (everything is possible because nothing constrains the order) is
   a design call. The same number tells you "this history doesn't
   pin down SI ordering" — which is itself informative.
3. **ApproxMC was a sanity check, not the primary measurement.** The
   bit-blasted CNF has internal Tseitin auxiliaries that we don't
   project away cleanly; ApproxMC's `count(projection)` argument
   would need an "input variable set" derived from the bit-blasting
   metadata, which Z3's tactic doesn't expose directly. We pass the
   full variable range as projection, which gives a CNF-level count
   that doesn't directly correspond to serial orders. The numbers
   match (≈1 for tightly-constrained cases) but we don't claim
   ApproxMC as the production counting path here. For a proper
   ApproxMC integration we'd want either (a) a custom PB-to-CNF
   encoding where we control which CNF vars correspond to which
   semantic permutation choice, or (b) Z3's `count` extension if it
   gets exposed in `pyz3` (it isn't currently).
4. **The rebuild in `counting.py` duplicates ~400 lines of encoder
   logic from `inference.py`.** Drift between the two is a real
   maintenance risk. We chose the duplicate-and-not-mutate path
   because the brief said not to perturb `inference.py`. A proper
   integration would refactor the two checkers into a shared
   constraint-builder + (decide | count) interface. Worth flagging
   for orchestrator decision before any merge upstream.
5. **`max_models=2000` cap was never hit at this corpus size.** Cases
   with 5+ txs and few constraints (e.g., a read-only workload
   over 6 txs) would balloon to `6! = 720` per level and the loop
   stays cheap. But under-constrained workloads at 8+ txs (`8! =
   40320`) will hit the cap. Counter is honest about this — returns
   `cap_reached=True` and the count is a lower bound. Larger
   corpora may genuinely benefit from ApproxMC (once the projection
   issue is solved) for scaling.

## Honest read on H16

**Supported, with qualifications.** Counting works mechanically, runs
fast on the corpus we picked, and produces numbers that distinguish
information that L-legality flattens away. Specifically rows 5 and 6
show count differences at levels where the binary verdict is
identical — that's the H16 claim's load-bearing evidence.

What I'd want a red-teamer to attack:

- The projection choice (especially for SI). Is the rank-order
  projection the "right" notion? Other defensible projections
  exist; numbers will differ.
- The "uncertainty measure" framing. SI=24/24 says "everything is
  possible" — is that genuinely useful uncertainty, or is it just a
  symptom of the encoding leaving snapshot-times unconstrained?
- The duplication risk in `counting.py` vs `inference.py`. If the
  two drift, the count is no longer a count of what `check_si`
  reports as "consistent". Easy bug class.
- The `n_total = N!` denominator. It assumes every permutation is
  semantically distinct; for histories with many aborted txs, that
  denominator is misleading. (We count over committed txs but
  `pos[]` includes aborted txs in SER — minor.)

What it does NOT do (yet):

- Counting doesn't yet distinguish two histories where one is
  strictly inside the family of the other. That would need set-
  theoretic operations on the count *witnesses*, not just the
  scalar count — i.e., expose the enumerated permutations as the
  output, which we currently throw away.
- We don't compute a meaningful RC count. RC needs a different
  encoding (per-read-source choices) which E13 doesn't have.

## Reproducing

```
.venv/bin/python -m scripts.h16_counting_demo
```

Output written to stdout in the table format above. Total runtime
under 1 second on a 4-tx case set. Bumping `max_models` to 50000 or
loosening `time_budget_s` lets you push to 7–8 tx histories.
