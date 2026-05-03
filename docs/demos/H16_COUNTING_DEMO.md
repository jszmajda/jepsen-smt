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
> headline numbers from 24→**108** on INSERT-DELETE-INSERT-NULL, 3→9
> on S2-shape DELETE, and 2→6 on read-only predicates. **The choice
> of projection is not a "design call" — it is a definition of what
> one is measuring.**

(R2 update on the IDIN number: the R1 paragraph reported `73` for
INSERT-DELETE-INSERT-NULL under event-rank. R2's re-derivation
(RED_TEAM_H16_COUNTING_R2.md Mutation F) with a fully-blocking
event-rank enumerator under both integer-blocking and rank-flip-
blocking strategies converges to 108. The R1 `73` is not reproducible
from this module and is treated as an R1 artifact. The qualitative
point — different projection ⇒ different headline — survives; the
specific number is updated.)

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

**R3 update (RED_TEAM_H16_COUNTING_R2 Mutation E follow-up).** R2
established that the prior 6-case `PICK_NAMES` was a curated subset
that masked 4 disagreements. The property test now sweeps every
boundary case in `e13_boundary_map.CASES` with N ≤ 4 committed
transactions — 48 cases, 96 assertions. The four disagreements R2
surfaced have been fixed in `counting.py`:

1. **Aborted-tx `pos[]` inflation** (case `aborted predicate reader`):
   `pos[]` was previously allocated over all txs (including aborted),
   producing extra distinct `pos[]` permutations that don't correspond
   to distinct serial orders. Fix: aborted-tx slots are constants,
   only committed txs participate in the projection.
2. **WRITE-DELETE-WRITE-NULL semantic bug**: the NULL-read encoding's
   "DELETE option" required all other writers to sit ≤w_tid or ≥reader,
   but PG row-state semantics make pure-WRITE writers no-ops inside
   the (delete, reader) window. Fix: only INSERT-effective writers
   are constrained.
3. **`delete-removes-from-pred-result` and `S2-shape DELETE pred=neq,v,0`**
   (matching-value bug): symmetrically, the matching-value encoding's
   "writer W is the latest" option allowed DELETE m before W, which
   would render W's WRITE a no-op on an initially-populated key. Fix:
   when W is non-INSERT-effective and key is initially-populated,
   DELETE m must be ≥ reader (not ≤W or ≥reader).

Mechanism for the fix: a new helper `_insert_effective_set(sk, obs,
key, exclude_tid)` returns the set of committed txs whose effective
contribution to `key` brings the row to a present state via INSERT.
Pure-WRITE writers on initially-populated keys are NOT in this set
(under PG row-state semantics, their WRITE is invisible across an
intervening DELETE).

For each of 48 boundary cases (N ≤ 4), the property test:
1. Enumerates all N! permutations of the committed tx commit order.
2. For each permutation, simulates PG row-state semantics tx-by-tx
   and checks whether the simulated reads match the observation.
3. For strict-SER, additionally requires real-time precedence.
4. Counts permutations that pass.
5. Asserts the result equals `count_ser_orders` /
   `count_strict_ser_orders` on the same observation.

Results: **96 assertions on 48 cases, all pass** (including the four
formerly-failing cases). SI is not brute-forced — its snapshot-time
freedom would require a different enumeration shape.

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
5. `n_total = N!` is over committed txs only. R3 (this revision)
   moved `pos[]` enumeration to committed-only too, so `count` and
   `n_total` are now over the same projection space. The
   `aborted predicate reader` case used to inflate to count=2 over
   the same n_total=1; it now reports count=1 / n_total=1.

## Honest read on H16

**Round-1 status (PARTIALLY SUPPORTED) restated.** Mechanical
correctness is supported (property test cross-validates against
independent brute-force on 12 assertions). The "isolation
uncertainty measure" framing is dropped. The projection choice is
documented as load-bearing in code, in this writeup, and in
`HYPOTHESES.md`. The ApproxMC bridge is gone.

**Defensibly supported claims after R3:**
- SER permutation counting (and strict-SER) is mechanically correct
  on the full small-N boundary corpus (96 brute-force assertions
  across 48 cases at N≤4, all pass post-fix).
- Counts under the committed projections distinguish observations
  that L-legality flattens (rows 5, 6 above; cross-corroborated by
  R1 mutation 6's N=3 cases).
- The relative count between SI and SER for the same observation
  carries qualitative information (does SI admit strictly more
  commit orders than SER?) that the binary verdict cannot express,
  and gives a forensic explanation of *why* the verdict is what it
  is.

**Open follow-up (R3 → R4 candidate):** the same encoding pattern
fixed here in `counting.py` is also present in `inference.py`'s
`check_ser` / `check_strict_ser` / `check_si`. The verdicts produced
by `inference.py` happen to match the textbook expected on every case
in the boundary corpus, but the strict-SER false-negative on
`WRITE-DELETE-WRITE-NULL` in particular is a latent bug: under PG
row-state, that history *is* strict-serializable (T0=W, T1=DELETE,
T2=W is no-op on absent, T3=NULL — real-time order is consistent),
but `check_strict_ser` returns False. The corpus's `expected:
serializable` for case 24 is a textbook artifact from before
`_tx_effective_state` adopted PG row-state semantics. R3 deliberately
does not change `inference.py`'s behavior or the case-24 expected
verdict — that's a separate hypothesis-management decision.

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
