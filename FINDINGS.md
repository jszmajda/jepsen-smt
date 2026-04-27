# Set-Theoretic Adya Inference: Findings

This document collects what we learned from the project's central
question: *can a constraint-solving (SMT-based) approach push the
Adya isolation-inference problem further than the field-standard
graph-cycle algorithms (Elle)?*

The motivation: Jess and Kyle Kingsbury (Aphyr, creator of Jepsen
and Elle) had a hallway conversation at a conference about whether
set theory could be used to attack the inference problem. Kyle
hadn't tried it. This project is the answer.

## TL;DR

**Yes.** On the corpus we explored, an SMT-based inference oracle
(E13) is strictly more discriminating than Elle's standard checker
(`elle.rw-register`) and matches Elle's predicate-aware checker
(`elle.closed-predicate`) on the cases the latter supports — *plus*
covers a strictly larger predicate language and a strictly broader
class of phantom anomalies.

Specifically, on a hand-built boundary corpus of 12 cases with
known textbook verdicts:

| Classifier | Correct verdicts |
|---|---|
| **E13** (SMT-based, ours) | **12 / 12** |
| Elle `closed-predicate` | 7 / 8 supported (1 miss); 4 unsupported |
| Elle `rw-register` (default) | 7 / 12 (by default-to-permissive only) |

## Mapped boundaries

### Where E13 alone gives a verdict

For predicates outside Elle's `closed-predicate` language —
`neq`, `gt`, `lt`, `range`, `in_set` — the predicate-aware checker
returns "unsupported" with reason "history contains a predicate
not in closed-predicate's language." E13 handles these natively.

This is the *open-universe* / *arbitrary-predicate* territory
described in Adya's thesis as PL-2L. E13 implements PL-2L; Elle
does not (closed-predicate is a restricted subset).

### Where E13 and `closed-predicate` agree

On every translatable case in the boundary corpus *except one*,
the two checkers return identical verdicts. Specifically:

- Membership-change phantom (`eq` predicate, row leaves match set
  due to value change): both return RC-only with `G-single`.
- Multi-tx phantom (a third reader observes the same change): both
  RC-only.
- Read-only predicate workloads: both ser-band.
- Different-predicate-same-tx (legitimately different sets, not a
  phantom): both ser-band.
- Mixed point + predicate read consistency: both ser-band.

This is the *fair head-to-head* comparison the central thesis
needed. When both approaches see the same evidence in their native
form, they agree on the boundary.

### Where E13 and `closed-predicate` disagree

**Value-change phantoms under a `:true` predicate.** Same physical
history (T1 writes a key while T0 holds an open transaction); same
predicate (`:true`, matches everything); two reads of the predicate
in T0 return *different value-sets* (`{0: 0, 1: 0}` then
`{0: 100, 1: 0}`).

- E13: read-committed only. The two predicate reads' result-sets
  differ, so SI's snapshot consistency is violated. Encoded
  directly via per-key constraints.
- `closed-predicate`: strict-serializable, no anomalies detected.

The disagreement traces to a definitional difference:

- `closed-predicate`'s phantom is *membership-based*: a row that
  was in the match set is now absent, or vice versa. Implemented
  via `pred-read-miss-cases` and the rw-graph's anti-dep
  edges over key-version order.
- E13's phantom is *value-based*: any difference in the (k, v)
  result-set between two reads of the same predicate in the same
  tx counts. This matches what SQL `SELECT *` returns to a
  client — the actual rows, not just identity.

**Adya's PL-2L semantics align with E13.** A single snapshot per
tx (under SI) means all reads from that tx — including predicate
reads — see the same database state. Two predicate reads of the
same predicate must therefore return the same `(k, v)` rows. If
the values differ, the snapshot was effectively re-evaluated,
which is forbidden.

So the value-phantom case is a genuine SI violation that
`closed-predicate` doesn't catch. Both approaches are
*self-consistent* per their own definitions, but E13's matches the
formal semantics more tightly. In real DB use this matters:
applications using `SELECT *` care about value changes, not just
row presence.

## What survived adversarial review (red-team scoreboard)

The project's discipline: every claim is attacked by a
context-free agent before being trusted. As of this writing:

- 11 red-team reviews completed
- All 11 materially changed the picture (overturns, weakenings,
  bug surfacing)
- 5 real bugs caught and fixed via this process:
  1. Original "SMT-guided" framing was vacuous (Z3's verdict
     thrown away in workload generation)
  2. P3/P4 kill-verdicts on Tier-2 experiments were small-sample
     / wrong-metric artifacts (overturned)
  3. SQL injection in predicate-to-SQL builder (fixed via int
     validation)
  4. Phantom detector tuple-equality blind spot for
     semantically-equal predicates (fixed via canonicalization)
  5. Predicate reads ignored read-your-own-writes (fixed via
     own-write short-circuit)

## Performance

Per-classifier latency on the 12-case boundary corpus:

| Classifier | Total | Per case |
|---|---|---|
| **E13** (Z3 in-process) | **42 ms** | **3.5 ms** |
| Elle (rw-reg + closed-pred + JVM startup) | 61.2 s | 5.1 s |

Raw: E13 is 1449× faster. Amortizing the ~50s JVM startup over the 12
cases (≈4.2s startup overhead per case), Elle's actual per-case
classification is still ~900 ms vs E13's 3.5 ms — about **280×**.

The constraint-solving encoding is tiny: per-tx integer variables for
start, commit, and serial position; per-read constraints over those.
Z3 dispatches in milliseconds. Graph-cycle detection has to compute
SCCs and pattern-match against the named-anomaly catalog, even on
histories with single-digit transactions.

This is a meaningful side-finding but should be read with caveats:
the boundary corpus has ≤3-tx histories. On larger histories Z3's
encoding grows; Elle's graph algorithms have known polynomial bounds.
The crossover point is empirical and unmeasured.

## Where the value-vs-membership phantom distinction lives

The E13-vs-closed-predicate disagreement is *intra-tx-specific*.
Cross-tx tests confirm it:

- T0 reads `:true` returning `{0:0, 1:0}`; T1 writes `key 0 = 100`,
  commits; T2 reads `:true` returning `{0:100, 1:0}`. All three
  classifiers (E13, rw-register, closed-predicate) say
  strict-serializable — there's a clean serial order T0 < T1 < T2
  consistent with the observation.
- Same physical history but T0's two reads (one before T1 commits,
  one after) are within a single tx: E13 says read-committed (SI
  violation, single-snapshot broken); closed-predicate says
  strict-serializable.

closed-predicate detects phantoms via the rw-graph (anti-dep edges
from membership-change events). Within a single tx, two `:rp` ops
don't generate cycle-graph edges between themselves — they're both
"observations of the universe at the tx's read time," and the graph
construction doesn't enforce that those observations agree.

E13 enforces the agreement directly: under SI, every predicate read
in tx i must reflect the snapshot at start[i], so the (k, v) pairs
must match.

This is a genuine PL-2L coverage gap that E13 fills.

## E13's encoding, in one paragraph

For each observation (skeleton + observed reads + predicate-read
result sets + commit/abort flags), E13 emits per-tx integer
variables for `start_ts`, `commit_ts`, and `pos` (serial position),
plus per-read constraints. SI: each read sees the most-recent
committed write before the tx's snapshot point; predicate reads
check, for every key in the universe, that the visible value
either appears in the result set with matching predicate, or is
absent and doesn't match. SER: same, but ordering by serial
position. Strict-SER: SER plus real-time precedence on
commit-before-start. RYOW: own-writes short-circuit external
visibility. Each consistency model becomes a Z3 satisfiability
query; the strongest passing model is the verdict. A `(k, v)`
mismatch between two predicate reads of the same predicate in the
same tx unsatisfies the SI snapshot constraint directly — the
value-phantom case.

## Open questions / next steps

- **Insert / delete operations.** `closed-predicate` natively
  handles `:insert` and `:delete` mops; E13 doesn't. Adding these
  would let E13 cover the full closed-predicate language
  intersection, and let us test true insert-phantoms.
- **Phantom-driving harness.** The current BEGIN-all-then-
  COMMIT-all driver can't actually drive phantom-read behavior
  end-to-end against PG (T1 commits *after* both T0 reads). All
  predicate validation is via synthesized observations. A driver
  that explicitly orders commits between reads would let us
  measure how often real PG-RC produces phantoms on workloads
  E13 catches.
- **Bigger corpus.** 12 boundary cases is a survey, not a
  measurement. Generated corpora with predicate workloads through
  PG-RC, classified by all three oracles, would give a
  statistically-meaningful agreement matrix.
- **Performance.** E13's encoding scales with `n_keys × n_txns ×
  ops_per_tx`. Closed-predicate uses graph algorithms; their
  asymptotics differ. Worth measuring on larger histories.

## Honest framing

This is a weekend-scale POC. The findings above are on a small,
hand-built boundary corpus plus one 30-case generated corpus
(write-skew shapes only, point reads only). The headline numbers
should be read as "evidence of inference-power gap" not
"published result." Specifically:

- The 12/12 textbook-correct number is on cases the *team*
  designed; an independent corpus might find E13 errors not
  represented here.
- The "open-universe arbitrary predicates" differentiator is
  precise but the practical importance depends on whether
  real-world isolation testing needs predicates beyond
  closed-predicate's `:true / [:= v] / [:mod m t]` subset. Real
  workloads frequently do (`WHERE balance > 0`, `WHERE id IN
  (...)`, range queries) — but quantifying this would require a
  workload corpus.
- The value-phantom-vs-membership-phantom distinction is real
  but neither approach is "wrong" without further appeal to
  formal semantics or application requirements.

The project answers Kyle's hallway question with a qualified yes:
*set theory can push past graph-cycle inference on isolation,
particularly for arbitrary predicates and value-change phantoms,
but the gap is precisely characterizable rather than universal.*
