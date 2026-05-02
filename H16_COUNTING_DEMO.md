# H16: Model counting (#SMT) over E13's encoding — round 2 cleanup

**Hypothesis (per `HYPOTHESES.md`, post-R1 restatement):**
> Mechanical SER permutation-counting under the rank-of-commit
> projection works and distinguishes information that binary
> L-legality flattens. Calling it an "isolation uncertainty measure"
> is overpromising; it's an observation-ambiguity-under-projection
> count.

**Status after R2 cleanup:** SUPPORTED for the restated claim. The
ApproxMC bridge is gone; the projection choice is named explicitly
as load-bearing; a property test cross-validates SER counts against
brute-force on N≤5; one operationally-meaningful question is
articulated below.

## What the counter does

`src/jepsen_smt/counting.py` rebuilds the constraint system that
`check_si` / `check_ser` / `check_strict_ser` already construct, then
*counts* satisfying assignments instead of just deciding satisfiability.

Single counting path: **blocking-clause enumeration in Z3**. For SER
and strict-SER, project on the `pos[]` permutation of committed txs;
for SI, project on the *rank order* of `commit[]` timestamps. Each
loop iteration: `solver.check()`, record the projection key, add a
blocking clause that forbids that exact key, repeat. Bounded by
`max_models` and a wall-clock budget — if hit, we report
`cap_reached=True` and the count is a lower bound.

**RC has no Z3 formula** in E13's encoder — `check_rc` is pure-Python.
We report a degenerate "binary" count: 1 if consistent, 0 otherwise.

The reference denominator `n_total` is `N!` over committed txs (the
total number of distinct serial orders if we ignore reads). It only
fits the rank/permutation projection committed to here; see below.

### What used to be here, and isn't anymore: the ApproxMC bridge

R1 review (`RED_TEAM_H16_COUNTING.md` Mutation 4) found the bridge
returned `count=1, consistent=True` on UNSAT cases (false positive
on infeasibility), was off by 120× on an N=5 free-permutation case,
and ~14× off on IDIN SI. The fundamental issue: the projection set
passed to ApproxMC was `range(1, next_var[0])` — *all* CNF variables
including Tseitin auxiliaries — not the input Boolean variables that
encode the serial order. The bridge has been removed from
`counting.py` and the demo. A correct ApproxMC integration would
require a custom PB-to-CNF encoding where we control which CNF vars
correspond to which semantic permutation choice; out of scope here.

## The projection is load-bearing

`counting.py`'s module docstring states this as a primary claim, not
a footnote. Reproducing the relevant paragraph here verbatim:

> A history that's "SER-consistent" admits some number of distinct
> serial orders that explain it. We count those orders. But there is
> no canonical "the count" — *what we count is a function of which
> projection we apply to the underlying SMT model space*. Round 1
> red-team review (`RED_TEAM_H16_COUNTING.md`, Mutation 2)
> demonstrated this concretely: swapping SI's projection from
> rank-of-commit to joint event-rank of starts+commits changed
> headline numbers from 24→73 on INSERT-DELETE-INSERT-NULL, 3→9 on
> S2-shape DELETE, and 2→6 on read-only predicates. **The choice of
> projection is not a "design call" — it is a definition of what one
> is measuring.**

Projections this module commits to:
- **SER / strict-SER**: project on the integer values of `pos[]`
  (the permutation of committed-tx positions). Adya's
  serializability is defined as the existence of a total order over
  committed transactions, so the natural counting unit is "how many
  such total orders explain the observation".
- **SI**: project on the *rank order* of `commit[]` integer
  timestamps over committed txs. Two SMT models with the same
  commit-rank are the same SI commit order.

Other equally-defensible projections exist (joint event-rank of
starts+commits; projection that includes aborted-tx positions; a
more aggressive projection over snapshot-time relative orders) and
they will give different numbers. **The "n_total = N!" denominator
only fits the rank/permutation projections committed to here.**
Cross-level (SI vs SER) count comparisons are best read
qualitatively (does L1 admit strictly more orderings than L2?) not
quantitatively (the literal ratio is in different "currencies").

## Results table

`scripts/h16_counting_demo.py` runs against six hand-picked boundary
cases. Format: `count / n_total` per level.

| Case | E13 verdict | RC | SI | SER | strict-SER |
|---|---|---|---|---|---|
| RYOW predicate (1 tx) | strict-ser | 1/1 | 1/1 | 1/1 | 1/1 |
| read-only predicates (2 txs, no writes) | strict-ser | 1/2 | 2/2 | 2/2 | 1/2 |
| membership-phantom eq (2 txs) | RC | 1/2 | 0/2 | 0/2 | 0/2 |
| insert-then-point-read (2 txs, RYO read forces order) | strict-ser | 1/2 | 1/2 | 1/2 | 1/2 |
| S2-shape DELETE pred=all sequential (3 txs) | strict-ser | 1/6 | 3/6 | 1/6 | 1/6 |
| INSERT-DELETE-INSERT-NULL (4 txs, real-time forces last) | SER | 1/24 | 24/24 | 12/24 | 0/24 |

These numbers match R1's headline. Property test
(`scripts/h16_counting_property.py`) cross-validates the SER and
strict-SER columns against an independent brute-force enumerator on
all six cases — see "Property test" below.

All counts completed in under 10 ms each on a 2026 MacBook (the cap
of 2000 models was never hit; budgets were 20 s).

## Property test

`scripts/h16_counting_property.py` cross-validates SER /
strict-SER counts via independent brute-force enumeration.

For each of the six demo histories (1 ≤ N ≤ 4), the property test:
1. Enumerates all N! permutations of the committed tx commit order.
2. For each permutation, simulates the underlying PG row-state
   semantics tx-by-tx — applying WRITEs as no-op-on-absent /
   set-on-present, INSERTs and DELETEs honoring `_is_initially_populated`
   for keys that are or aren't initially present, predicate reads
   over the resulting universe — and checks whether the simulated
   reads match the observation.
3. For strict-SER, additionally requires the permutation respect
   real-time precedence (`commit_ns[i] < start_ns[k] ⇒ i < k`).
4. Counts permutations that pass.
5. Asserts the result equals `count_ser_orders` /
   `count_strict_ser_orders` on the same observation.

Results (all six cases, N≤4):

| case | brute SER | E13 SER | brute strict-SER | E13 strict-SER |
|---|---|---|---|---|
| RYOW predicate | 1 | 1 | 1 | 1 |
| read-only predicates | 2 | 2 | 1 | 1 |
| membership-phantom (eq) | 0 | 0 | 0 | 0 |
| insert-then-point-read-cross-tx | 1 | 1 | 1 | 1 |
| S2-shape DELETE pred=all | 1 | 1 | 1 | 1 |
| INSERT-DELETE-INSERT-NULL | 12 | 12 | 0 | 0 |

All 12 assertions pass. (SI is not brute-forced — its snapshot-time
freedom would require a different enumeration shape.)

## Operationally-meaningful question

**Question:** *If our SUT advertises serializability but we observe
a history that's only SI-legal (not SER-legal), how much weaker than
promised is the SUT's behavior, beyond the binary "violates SER"?*

The binary verdict says yes/no. The count gives a quantitative read:

- The fraction of SI-legal commit orders that *also* survive SER
  tells us how rare the SER-legal subset is *for this observation*.
- The number of SER orderings the observation admits, when nonzero,
  bounds the forensic-explanation space: "there is exactly one
  serial order that explains this observation" is qualitatively
  different from "there are six".

A small example: take INSERT-DELETE-INSERT-NULL (the row-6 case
above). E13 says SER-consistent. The count says SER admits 12 of 24
permutations. For a SUT advertised as SER, observing this history
tells the operator:

1. The history *is* explainable by SER. Good.
2. But there are 12 distinct serial orders consistent with it — i.e.,
   the observation under-determines the actual commit order by a
   factor of 12. A SUT that produces strict-SER outputs would in
   principle constrain to 0 (this case shows real-time fails) or 1
   (a fully constrained case).

Now for the *concrete* operational lever: row 5 (S2-shape DELETE)
shows SER=1 vs SI=3. If a SUT promises SER but a stress test starts
producing histories that look like row 5, and the SI count for those
observations consistently sits above the SER count, that's
quantitative evidence that the system is leaking SI-style
snapshot-decoupled commit orderings — *before* any single observation
becomes outright SER-illegal. The count provides a leading indicator
that L-legality alone cannot.

**Honest caveat.** I cannot point to a real production isolation
question that would *require* counts rather than just verdicts. The
strongest version of this argument is forensic: when an SER-illegal
history is found, the SI count tells you "and SI would have admitted
N orderings explaining this", which is useful for explaining-to-a-
human *why* SER is the right level for the workload. The operational
"leading-indicator" framing is plausible but I have not validated it
against any real workload. **The count is more useful for explaining
findings than for catching them.**

A second example, simpler and tighter: the row-5 S2-shape DELETE
case has SER count = 1 and SI count = 3. The single SER order is
fully forced; the three SI orders correspond to three distinct
snapshot-time placements that all satisfy SI. *If* an operator is
trying to tell whether their SUT is "really SER" vs "SI that mostly
looks like SER", running a corpus of S2-shape DELETE-style probes and
watching for SER-count = 1 vs SI-count > 1 outcomes gives a
quantitative split — every SUT that is genuinely SI but not SER will
*produce* histories where SI count > SER count, even when both are
nonzero. A pure SER SUT can't produce such a history (because every
order it permits must be in the SER-count set). This is a real
distinction the binary verdict misses on histories that pass both
levels.

## What the count does NOT do

1. The count is *under a chosen projection*. Other projections give
   different numbers. The module docstring says this in plain text.
2. SI=24/24 on row 6 is "the commit-rank is unconstrained under SI
   for this observation given the reader's snapshot-time freedom".
   That is a real structural property of the SI encoder on this
   observation (Mutation 5 of R1 stress-tested it on N=4 read-from
   chains and confirmed SI counter returns 1/24 when commit-order is
   forced; the 24/24 reflects genuinely unconstrained commit-order,
   not an encoder bug). It does *not* mean "this SUT could be doing
   anything"; it means "this *observation* is consistent with any
   commit order under SI".
3. The rebuild in `counting.py` duplicates ~400 lines of encoder
   logic from `inference.py`. Drift between the two is a real
   maintenance risk; the brief said not to perturb `inference.py` so
   the duplication stands. A proper integration would refactor the
   two checkers into a shared constraint-builder + (decide | count)
   interface. R1 mutation 3 attempted to surface drift on the demo
   set and could not, but the risk is real.
4. Counting RC is degenerate (`check_rc` is pure-Python; no formula).
5. `n_total = N!` assumes every permutation is semantically distinct;
   for histories with many aborted txs that's misleading. We count
   over committed txs but `pos[]` includes aborted txs in SER —
   minor, called out in `_position_key_ser`.

## Honest read on H16

**Round-1 status (PARTIALLY SUPPORTED) restated.** Mechanical
correctness is supported (property test cross-validates against
independent brute-force on 12 assertions). The "isolation
uncertainty measure" framing is dropped. The projection choice is
documented as load-bearing in code, in this writeup, and in
`HYPOTHESES.md`. The ApproxMC bridge is gone.

**Defensibly supported claims after R2:**
- SER permutation counting (and strict-SER) is mechanically correct
  on a small corpus (12 brute-force assertions, all pass).
- Counts under the committed projections distinguish observations
  that L-legality flattens (rows 5, 6 above; cross-corroborated by
  R1 mutation 6's N=3 cases).
- The relative count between SI and SER for the same observation
  carries qualitative information (does SI admit strictly more
  commit orders than SER?) that the binary verdict cannot express,
  and gives a forensic explanation of *why* the verdict is what it
  is.

**What I am not claiming:**
- That this is a useful "isolation uncertainty" measure. R1 retired
  that framing and R2 does not bring it back.
- That the count generalises beyond the corpus probed here. Larger
  N would benefit from a real ApproxMC integration with a correct
  projection set; we don't have that.
- That the SI and SER counts are quoted in the same currency. They
  use different projections and the literal ratio is meaningful
  qualitatively, not as a probability.

## Reproducing

```
.venv/bin/python -m scripts.h16_counting_demo
.venv/bin/python -m scripts.h16_counting_property
```

The demo prints the table above; the property test prints
`PASS (12 assertions on 6 cases)` or fails noisily.
