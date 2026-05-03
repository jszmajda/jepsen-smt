# Experimentation Plan: SMT-Augmented Jepsen

A breadth-first portfolio for the thesis in `thesis.md`. The goal is to
search the *semantic space* of "what does it mean to add SMT (or graph /
set / order theory) to Jepsen?" — not to converge prematurely on the
edge-proximate fuzzing path. Each experiment below is intentionally
divergent on at least one axis from its neighbors so we can see which
levers actually move the needle.

## Axes of variation

Every experiment is a point in this 5D space. The matrix shows which
levers each one pulls so the breadth is visible at a glance.

| Axis                | Lever                                                        |
| ------------------- | ------------------------------------------------------------ |
| **Input gen**       | How candidate histories are *chosen*                         |
| **Structural**      | What graph / algebraic object models the system              |
| **Pruning**         | What we can *prove away* and never test again                |
| **Oracle**          | How we *judge* what we ran                                   |
| **Logic richness**  | What theories beyond plain QF_LIA we lean on                 |

| #   | Experiment                                       | Input | Struct | Prune | Oracle | Logic |
| --- | ------------------------------------------------ | ----- | ------ | ----- | ------ | ----- |
| E1  | SMT edge-proximate fuzzing (thesis baseline)     | ●●●   |        |       |        | ●●    |
| E2  | Differential solver portfolio (Z3 / cvc5 / Yices)| ●●    |        |       | ●      | ●●●   |
| E3  | Tracer-bullet edge detection (local search)      | ●●●   | ●      |       |        | ●●    |
| E4  | SMT-guided MCMC / simulated annealing            | ●●●   |        |       |        | ●●    |
| E5  | Adya dependency-graph motif coverage             | ●●    | ●●●    |       | ●      | ●●    |
| E6  | Happens-before DAG synthesis                     | ●●    | ●●●    |       |        | ●●    |
| E7  | Vector-graph state embedding (manifold search)   | ●●    | ●●●    |       |        | ●     |
| E8  | Impossible-state knowledge base (set pruning)    |       | ●●     | ●●●   |        | ●●    |
| E9  | Bounded saturation + #SMT model counting         | ●     |        | ●●●   | ●●     | ●●    |
| E10 | SMT-verified Elle witnesses (independent oracle) |       |        |       | ●●●    | ●●    |
| E11 | Differential isolation testing across SUTs       | ●     |        |       | ●●●    | ●     |
| E12 | Multi-clock timestamp solving                    | ●●    | ●      |       | ●      | ●●●   |

---

## E1 — SMT edge-proximate fuzzing (Z3, thesis baseline)

**Hypothesis.** Histories that are SI-legal but one predicate-flip from
Long Fork or write skew make a buggy SUT fail more often than
undirected random histories of the same size and operation alphabet.

**Method.** As described in the thesis: Adya-style dependency-graph
encoding in Z3, two query modes (witness, edge), Hamming-distance
proximity metric, SQLite + a deliberately-weakened proxy as SUT.

**Why it's the anchor.** Establishes the encoding, harness, and oracle
that almost every other experiment reuses. Everything else is a
substitution at one of the axes — keep this small and clean so the
substitution surface stays clean.

**Fast-fail probe (~1h).** Hand-encode a 4-tx, 2-key Long Fork
skeleton. Ask Z3 (a) for a witness, (b) for a "legal but one-flip-
from-LF" history. By hand, verify the witness is anomalous and that
flipping the indicated predicate in the edge-mode result *actually*
produces the witness. **Kills the experiment** if edge mode returns
histories where no single predicate flip yields an anomaly — Hamming-
on-predicates is the wrong proximity metric and the whole edge-mode
framing must be restructured before scaling up.

**Success criteria.**
- *Minimal:* encoding produces histories Elle agrees are anomalous in
  witness mode and legal-but-close in edge mode; harness runs end-to-end
  against SQLite; `compare.py` is instrumented with CIs.
- *Strong:* SMT-edge mode finds SI anomalies (write skew / lost update /
  read skew / long fork) in PostgreSQL `REPEATABLE READ` at ≥ 2× the
  rate of undirected random over a fixed wall-clock budget, with the
  CI excluding 1×. SQLite SERIALIZABLE in parallel run shows zero
  anomalies for both methods (encoder sanity check).
- *Negative is success:* SMT-edge ties random — directed generation
  isn't the bottleneck; modeling or shrinking is. Worth knowing before
  investing further.

---

## E2 — Differential solver portfolio (Z3 vs cvc5 vs Yices2)

**Hypothesis.** Different SMT solvers prefer different *classes* of
satisfying models. If true, the same encoding will yield qualitatively
different histories (and expose different SUT bugs) across solvers —
which is a free way to widen the search at no encoding cost.

**Method.** Wrap E1's encoding in SMT-LIB so the solver is swappable.
Run the same skeleton through Z3, cvc5, and Yices2; record (a) latency
per query, (b) shape statistics of returned histories (operation mix,
concurrency, predicate density), (c) which SUT bugs each catches.
cvc5's stronger UF reasoning and quantifier handling may matter once
we encode predicate semantics symbolically rather than concretely.

**Why divergent.** Treats the *solver* itself as the experimental
variable. Tells us whether "use SMT" or "use Z3 specifically" is the
load-bearing claim.

**Restructured framing.** The original Jaccard-on-bug-sets metric is
statistically unsound at weekend scale (small denominators dominate
the metric). Pivot to *model-shape diversity*: for the same query,
how different are the histories each solver returns? Bug-finding
becomes a downstream observation, not the primary claim.

**Fast-fail probe (~30 min).** Run "find a Long Fork witness" through
Z3, cvc5, Yices2 with the same SMT-LIB query. Compare returned
models structurally (op order, predicate values, schedule timestamps).
**Kills the diversity framing** if the three solvers return the same
canonical model on >80% of skeletons — solver diversity isn't there
to exploit and we collapse the experiment to single-solver work.

**Success criteria.**
- *Minimal:* all three solvers run the shared SMT-LIB encoding to
  completion on small skeletons; per-solver latency and timeout rates
  recorded.
- *Strong:* on the *same* SMT-LIB query, the three solvers return
  models that disagree on ≥ 30% of operation-order positions across
  a corpus of skeletons. This is the *model-shape* diversity claim;
  any bug-finding implications are observational, not the primary test.
- *Negative is success:* solvers return near-identical models —
  solver choice isn't an axis worth pulling; simplifies later
  experiments and rules out a class of "free diversity" hopes.

---

## E3 — Tracer-bullet edge detection (local search around candidates)

**Hypothesis.** The legal/illegal boundary in history-space is locally
clustered: if one history is close to an anomaly, its neighbors are
disproportionately likely to be too. A cheap local-search loop ("fire
tracer bullets in every direction, see which neighborhoods light up")
will find more anomalies per CPU-second than re-querying Z3 from
scratch each time.

**Method.** Start from a legal history H. Generate K mutated neighbors
(flip one predicate, swap two operation orders, retime one transaction)
and ask Z3 a *cheap* check-only query per neighbor: is this still
legal, and if not which anomaly does it witness? Build a heatmap of
"directions" that cross boundaries; resample mutations preferentially
from the hot directions. Iterate.

**Why divergent.** The whole-encoding query model in E1 treats every
candidate as independent. E3 treats history-space as a manifold to be
walked, with SMT as the local oracle, not the generator.

**Fast-fail probe (~1.5h).** Take 5 SI-legal histories from E1's
witness mode (ones close to anomaly). For each, generate 20 single-
mutation neighbors and SMT-check legality. Compute the empirical
clustering coefficient: P(neighbor anomalous | center close to
boundary) vs P(neighbor anomalous | center far from boundary).
**Kills the experiment** if those two probabilities are within 2× —
the boundary is rugged, locality reuse won't pay, and E4 dies
along with it.

**Success criteria.**
- *Minimal:* tracer-bullet loop runs end-to-end with a reusable
  catalog of mutation operators; per-direction hit-rate heatmap is
  produced.
- *Strong:* ≥ 1.5× anomalies per Z3-call vs E1 cold-query mode at
  equal CPU budget, demonstrating that locality reuse is real.
- *Negative is success:* no improvement over E1 — the boundary is
  rugged not smooth, and we should not invest in mutation-loop
  approaches for this domain.

---

## E4 — SMT-guided MCMC / simulated annealing

**Hypothesis.** A Metropolis chain over histories, with proposals
drawn from small SMT-feasible perturbations and an energy function of
"distance to nearest anomaly under SI", will converge to anomaly
witnesses faster than uniform sampling and cover a broader region of
history-space than greedy edge-mode (E1).

**Method.** Energy E(h) = Hamming distance from h to the closest
anomalous history reachable by one predicate flip; estimate E via a
single MaxSMT call. Proposal: small structural mutation. Accept with
probability `min(1, exp(-ΔE/T))`, anneal T downward. Run 10 chains
in parallel from random starts.

**Why divergent.** E3 is greedy local search; E4 is *stochastic* with
provable mixing properties and built-in escape from local minima.
Different convergence regime, different coverage profile.

**Restructured framing.** E4 stacks two leaps of faith on top of E3:
boundary locality (E3) *and* multiple disconnected basins (E4). If
E3's probe fails, E4 is dead. If E3's probe passes, run E4's own
gating probe below.

**Fast-fail probe (~2h, gated by E3 passing).** Take 10 SI-legal
histories. From each, BFS via single mutations within a fixed budget
B. Track whether the discovered components merge. **Kills the
experiment** if all components merge quickly under simple BFS —
there's only one basin, no need for stochastic escape, and greedy
E3 dominates anything MCMC could buy.

**Success criteria.**
- *Minimal:* MCMC chains mix — no chain stays in the same energy basin
  for the entire budget; acceptance rate falls in a sane band (10–60%).
- *Strong:* better unique-motif coverage than E1 and E3 at equal
  budget, with at least one motif reached *only* by E4.
- *Negative is success:* chain stays in same basin or coverage matches
  greedy E3 — anomaly landscape isn't disconnected enough to need
  stochastic escape.

---

## E5 — Adya dependency-graph motif coverage

**Hypothesis.** Anomaly classes correspond to specific motifs in the
DSG (Direct Serialization Graph): G0 = WW cycle, G1a = aborted read,
G1b = intermediate read, G1c = circular info flow, G2-item = item-AD
cycle, G2 = predicate AD cycle. Treating "motif coverage" the way
fuzzers treat "branch coverage" should expose anomaly classes that
random + edge-mode both miss because they're not specifically
targeted.

**Method.** Encode each motif as its own SMT predicate over the
dependency graph variables. Run one campaign per motif, asking Z3 to
synthesize a witness. Then run the union as a swarm — pick a random
motif per skeleton, fuzz it, repeat. Coverage metric = motifs hit per
minute.

**Why divergent.** Switches from "distance to anomaly" (continuous,
Hamming-style) to "presence of specific graph motif" (discrete,
combinatorial). Different selection pressure.

**Caveat — motif commensurability.** "Motifs hit per minute" treats
motifs as comparable units, but G0 is far easier to synthesize than
G2-predicate. Report per-motif rates separately, not aggregated.
The "≥1 motif only one method hits" criterion is also vacuously
satisfiable by encoding a motif (e.g. G2-predicate) the random
generator's alphabet can't even *express* — make sure target motifs
are reachable by random in principle before counting it as a win.

**Success criteria.**
- *Minimal:* SMT synthesizes a witness for each Adya motif (G0, G1a,
  G1b, G1c, G2-item, G2) within the budget; encoding cross-checks
  against a hand-built example per motif.
- *Strong:* motif-targeted swarm campaigns hit ≥ 1 motif that random
  and E1 never hit over the same budget *and that motif was reachable
  by random's operation alphabet in principle* — proves combinatorial
  targeting (not alphabet expansion) buys real coverage.
- *Negative is success:* random + E1 hit all motifs at comparable
  rates — the fine-grained taxonomy doesn't matter for fuzz selection.

---

## E6 — Happens-before DAG synthesis

**Hypothesis.** Modeling time explicitly as a DAG (T1 → T2 means T1
must commit before T2 starts) and asking SMT to enumerate *maximal
antichains* (sets of maximally concurrent transactions) yields the
schedules most likely to expose isolation bugs, because that's where
the SUT's concurrency control is under maximum stress.

**Method.** From a skeleton, derive the must-precede edges (program
order within a transaction; explicit dependencies between
transactions). Use SMT to find schedules that maximize antichain
width subject to legality. Run those at the SUT.

**Why divergent.** Other experiments treat ordering as a free
variable inside Z3. E6 elevates ordering to *the* variable of interest
and tests the hypothesis that anomalies cluster at maximum-concurrency
points.

**Fast-fail probe (~1.5h).** Hand-build 10 skeletons of varying
intrinsic concurrency. For each, run E1's edge-mode and tabulate
(antichain width of resulting schedule, anomaly observed in SUT).
Eyeball the contingency table. **Kills the experiment** if the
rank correlation has the wrong sign or sits visibly at 0 — the
"max concurrency = max stress" premise is wrong on this domain
(e.g. wide concurrency triggers conservative locking paths that
*reduce* anomaly likelihood).

**Success criteria.**
- *Minimal:* maximal-antichain SMT solver works on skeletons up to
  the size used in E1; per-skeleton width distribution is recorded.
- *Strong:* positive correlation (Spearman ρ ≥ 0.3, with N ≥ 50
  skeletons so the 95% CI excludes 0) between antichain width at
  commit and anomaly rate, validating the "max concurrency = max
  stress" hypothesis.
- *Negative is success:* no correlation — anomaly likelihood is
  independent of concurrency width, and we should drop concurrency-
  maximization from later experiments.

---

## E7 — Vector-graph state embedding (manifold search)

> **Tier: post-POC research direction, not a weekend experiment.**
> The "discrete combinatorial space embeds into a smooth manifold"
> assumption is a research bet, not a tested premise. Requires a
> labeled corpus that itself depends on Tier-1 experiments succeeding.
> Keep the section as a stub for the breadth claim; do not chase the
> Strong criterion until E1/E5/E9 land cleanly.

**Hypothesis.** Database states (per-key version vector + open-tx
mask + uncommitted-write set) embed into a vector space where the
legal/illegal boundary is locally smooth. If true, a learned boundary
function trained on SMT-labeled samples is cheaper to query than Z3
and good enough to direct fuzzing.

**Method.** Sample N states at random from skeleton expansions; label
each with SMT (legal? closest anomaly?). Train a simple classifier
(logistic regression first, then a small NN) on the embedding. Use
the classifier's gradient to propose new candidates near the
boundary. Validate every Kth proposal with full SMT.

**Why divergent.** Uses SMT only for *labels*, not for generation.
Tests whether the structure SMT discovers can be *learned* and
amortized — important for scaling to histories larger than Z3 can
handle directly.

**Success criteria.**
- *Minimal:* classifier trains and reaches AUC ≥ 0.7 on held-out
  SMT-labeled samples for the skeleton size it was trained on.
- *Strong:* classifier-guided fuzzing matches E1's anomaly hit rate
  while using ≤ 10% of the Z3 calls — i.e. the structure SMT finds
  amortizes into a cheaper proxy.
- *Negative is success:* AUC collapses on out-of-distribution skeleton
  sizes — boundary structure isn't transferable, and SMT must be in
  the loop.

---

## E8 — Impossible-state knowledge base (set-theoretic pruning)

**Hypothesis.** Many skeleton equivalence classes provably cannot
witness any anomaly under any isolation level we care about (e.g.
single-transaction histories, write-only histories with no concurrent
reads). Computing this offline once and *excluding* those classes
from every future campaign is pure savings.

**Method.** Define an equivalence relation on skeletons (operation
counts, predicate arities, dependency-graph isomorphism). For each
class representative, run an SMT *unsat* query: "does any anomaly
witness exist in this class for any of {RC, SI, SER}?" If unsat,
add the class to a knowledge-base artifact. Subsequent campaigns
reject candidates whose class is in the KB before sending them to
the SUT.

**Why divergent.** Every other experiment is about generating *more*
candidates. This one is about generating *fewer* — using SMT
exhaustively, once, to shrink the search space permanently.

**Fast-fail probe (~1h).** Hand-define one obvious-zero-anomaly
equivalence class (e.g. "single-tx histories" or "write-only
histories with no concurrent reads"). Prove unsat-for-anomaly via Z3
in one shot. Generate 100 random skeletons; report what fraction
fall into this one class. **Kills the experiment** if the obvious
zero-anomaly class contains <5% of the random distribution — the
upper bound on pruning rate is too low to ever justify the
engineering, no matter how many additional classes you eventually
identify. Also kills it if graph-isomorphism canonicalization is
itself slower than running the candidate.

**Success criteria.**
- *Minimal:* equivalence relation defined and at least one impossible
  class proven unsat for at least one isolation level; KB persisted
  in a reusable artifact.
- *Strong:* with KB enabled, ≥ 25% of candidates are pruned pre-execution
  *without* missing any anomalies in cross-validation against an
  unpruned baseline run, *and* the KB-membership check is at least
  10× cheaper than running the candidate (so pruning is a real time
  saver, not CPU-shuffling).
- *Negative is success:* either KB stays small (encoding is too coarse
  to prove unsat) or excludes anomaly-bearing classes (relation is
  unsound) — both findings shape later encoding work.

---

## E9 — Bounded saturation and #SMT model counting

**Hypothesis.** For small bounded skeletons (≤ 6 ops, ≤ 3 keys), we
can *enumerate* all distinct histories modulo equivalence, count how
many are anomalous under each isolation level, and use that as a
closed-form benchmark. This calibrates every other experiment: any
generator's hit rate has a theoretical ceiling we can compute.

**Method.** Use a model-counting SMT solver (`bv2cnf` + an approximate
counter like ApproxMC, or cvc5 with `--produce-models` in a loop with
blocking clauses). Compute |legal| / |anomalous| per skeleton. Plot
each method's empirical hit rate against the analytic ceiling.

**Why divergent.** Everyone else is racing to find anomalies. E9 asks
*what fraction of the possible bugs are findable at all*. Gives a
denominator to every numerator the other experiments produce.

**Fast-fail probe (~1h).** On the smallest non-trivial skeleton
(3 ops, 2 keys), encode legality-under-SI as a Boolean formula and
hand it to ApproxMC. Time the count. **Kills the experiment** at the
weekend scale if even the (3 ops, 2 keys) count takes > 10 minutes
of solver time — the CNF blowup is too severe to scale up to
(4–6 ops, 2–3 keys), and the "closed-form benchmark" becomes
unreachable. Pivot to enumeration via Z3 with blocking clauses on
toy skeletons only.

**Success criteria.**
- *Minimal:* enumeration completes for skeletons up to (4 ops, 2 keys);
  table of |legal| / |anomalous| produced for SI and one other level.
- *Strong:* gap-to-ceiling computed for E1, E5, and random with CIs;
  identifies which experiments are leaving findable bugs on the table.
  Also: report the result under at least two reasonable equivalence
  relations, since the count can shift by orders of magnitude.
- *Negative is success:* enumeration is intractable beyond toy size —
  this is itself a load-bearing finding because it limits how
  trustworthy any other method's relative rankings can be.

---

## E10 — SMT-verified Elle witnesses (independent oracle)

> **Tier: post-POC research direction, not a weekend experiment.**
> Tooling-blocked (no Clojure CLI per INSTALL_NOTES.md) *and* the
> "alternate Cerone-style encoding" is itself multi-week formalization
> work. A buggy alternate encoding produces meaningless disagreements
> (no oracle exists to triage them). Keep as a stub.

**Hypothesis.** Elle is the field-standard isolation checker, but
it's a single implementation of a complex spec. An *independent* SMT
re-check of every Elle-flagged anomaly will find disagreements; those
disagreements are bugs in either Elle, our encoding, or the spec
itself. All three are valuable.

**Method.** When Elle reports anomaly A on history H, encode H and A
as an SMT formula F using a *deliberately different* encoding (e.g.
encode atomic visibility per Cerone et al. instead of Adya). Check
satisfiability: if unsat, Elle and the SMT encoding disagree.
Triage every disagreement.

**Why divergent.** Doesn't generate inputs at all. Treats SMT as a
*proof-checker* alongside Elle. Useful even if the rest of the
program produces no novel inputs.

**Success criteria.**
- *Minimal:* the alternate (Cerone-style) encoding re-checks at least
  one published Jepsen anomaly and agrees with Elle's verdict.
- *Strong:* at least one disagreement is found and triaged to one of
  {Elle bug, our encoding bug, spec ambiguity} — any of the three
  outcomes is publishable.
- *Negative is success:* zero disagreements over the corpus — a
  positive endorsement of Elle's robustness, useful to cite.

---

## E11 — Differential isolation testing across SUTs

**Hypothesis.** Two databases that both claim "snapshot isolation"
will, on the same generated history, sometimes return different
results. SMT can decide a priori whether *any* divergence is allowed
by the spec; therefore divergence under a no-divergence-allowed
history is a bug in (at least) one of them.

**Method.** Generate H via E1 or E5. Run H against {SQLite-SI-shim,
PostgreSQL-SI, MySQL-SI, CockroachDB-default}. For each pair, check
SMT for "is observation O₁ ∧ O₂ jointly satisfiable under SI?". If
unsat, log a bug (or a spec disagreement).

**Why divergent.** Multi-SUT instead of single-SUT. The SMT role
shifts from generator to *equivalence judge*. Naturally produces
real-world bugs (or real-world spec disagreements between vendors,
which is also valuable).

**Fast-fail probe (~2h).** `brew install postgresql@16`, start it
locally, then run the same 5 trivial concurrent-transaction histories
against SQLite SERIALIZABLE and Postgres SI. Check whether the SUTs'
externally-observable read-sets are even *measurable* without a
custom timestamp-injection layer. **Kills the experiment** if SQLite's
commit serialization is so tight that no concurrency reaches the
overlap window between the two SUTs — you'd need to deliberately
weaken SQLite to produce divergence at all, at which point the
divergence is a property of the weakening, not of either real SUT.

**Success criteria.**
- *Minimal:* harness drives at least two SUTs from the same generated
  history; pairwise divergence-rate matrix produced.
- *Strong:* at least one SUT-pair divergence is flagged by SMT as
  unsat under the shared isolation spec — i.e. a real bug or vendor
  spec disagreement. **Caveat:** most divergences will be vendor
  spec interpretation differences, which is interesting in its own
  right but is not the same as a bug.
- *Negative is success:* SUTs always agree on histories from edge
  mode — strong evidence the targeted SUTs implement the spec
  consistently.

---

## E12 — Multi-clock timestamp solving

> **Tier: post-POC research direction, not a weekend experiment.**
> Encoding HLC / TrueTime / NTP-skew correctly is thesis-chapter-scale.
> The targeted SUTs (Spanner-likes, CockroachDB) need clusters with
> controllable clock skew — not part of INSTALL_NOTES tooling. Keep
> the section as a stub for the breadth claim and the long-term
> direction.

**Hypothesis.** For databases whose isolation guarantees depend on
clock semantics (Spanner-style TrueTime, CockroachDB HLC,
NTP-skew-bounded), an SMT theory of clocks (with skew, monotonicity,
and uncertainty intervals as first-class) can synthesize histories
that are legal under one clock model and anomalous under another. The
delta between models is the attack surface.

**Method.** Add to the encoding a clock theory: each operation has a
local-clock variable; constraints link local clocks via bounded skew.
Encode each clock discipline (perfect, NTP±50ms, HLC with causal
links, TrueTime with 7ms uncertainty) as a constraint set. Synthesize
histories satisfying legality under one set and anomaly under
another.

**Why divergent.** Most other experiments assume a perfect global
clock. E12 makes the clock the variable, which matches how distributed
DB isolation actually fails in production.

**Success criteria.**
- *Minimal:* clock theory encodes for at least two disciplines (e.g.
  perfect clock vs HLC) and the encoding is satisfiable on toy
  skeletons.
- *Strong:* synthesize at least one history that is legal under one
  clock model and anomalous under another, with concrete clock-bound
  parameters — directly attacks distributed-DB clock assumptions.
- *Negative is success:* the clock disciplines we encoded all admit
  the same anomaly set on our skeletons — clock semantics aren't a
  meaningful axis for the chosen isolation level, focus elsewhere.

---

## E13 — Set-theoretic Adya/Elle inference (central-thesis experiment)

> **Origin.** This is the experiment that motivated the whole project.
> Jess and Aphyr (Kyle Kingsbury, Jepsen/Elle) discussed at a
> conference whether set theory could be pushed against the
> Adya-Elle isolation-inference problem. Kyle hadn't tried it. This
> experiment is the answer.

**Hypothesis.** Given an observed history — a set of transactions
each annotated with `(predicate?, read-set, write-set, commit?)` —
a set-theoretic / SMT encoding of the Adya dependency-graph rules
can produce a *positive certification* of the strongest consistency
property the SUT demonstrates, not just a negative bug-detection
verdict. With predicates included (PL-2L), this is sharper than
Elle's item-level inference; without quantitative compositionality
(model-counting over compatible orderings), it produces "perfect"
verdicts where Elle produces "consistent-with" verdicts.

**Method.**

The encoding works on observations, not generations:

- Each transaction is a node. Per-tx integer variables
  `start_ts[i]`, `commit_ts[i]`, `aborted[i]`.
- Read-set R_i = {(k, v) : tx i observed read of v on key k}.
- Write-set W_i = {(k, v) : tx i issued a committed write of v on k}.
- Direct WR edges: T_j → T_i if (k, v) ∈ R_i ∧ (k, v) ∈ W_j ∧ ¬aborted[j].
- Direct WW edges: T_j → T_i if W_j ∩ keys(W_i) ≠ ∅ ∧ commit_ts[j] < commit_ts[i].
- Anti-dependency (RW) edges: T_i → T_j if some (k, v_old) ∈ R_i,
  (k, v_new) ∈ W_j, and i did not see j's write.
- Predicate read-set extension: a predicate-read with WHERE-clause φ
  has read-set {(k, v) : v matches φ} — a *symbolic* set with which
  the SMT engine reasons directly, not enumerated rows.

Queries (each maps to a different consistency level):

1. **Read-Committed certification.** No T_j → T_i WR edge from an
   aborted T_j and no read of a value never written. Easy unsat
   query.
2. **Snapshot-Isolation certification.** A consistent snapshot point
   exists per tx such that all reads come from committed writes
   visible at that point. SMT existentially quantifies over
   `snapshot_ts[i]` per tx.
3. **Serializability certification.** A topological order over
   committed txs exists consistent with the union of WR ∪ WW ∪ RW
   edges — i.e., the dependency graph is acyclic. SMT checks
   satisfiability of "exists a total order respecting all edges."
4. **Strict-serializability certification.** Same as serializability
   plus the order respects real-time observations (per-tx wall-clock
   `commit_ts < other.start_ts` whenever those are observable).
5. **Quantification (the model-counting angle).** For an observed
   history that admits multiple legal serial orderings, count them.
   ApproxMC over the SMT formula gives "this history admits 1
   serial order" (perfect knowledge) vs "admits N orders, here are
   the unforced edges" (uncertainty quantification). Elle does not
   quantify this; we can.

**Why this is the load-bearing experiment.** Every other experiment
in this plan is about *generating* test workloads. E13 is about
*classifying* observations — which is the actually-hard part of
isolation testing and the part Aphyr's existing tooling does
operationally rather than via formal inference. The project's
original motivation was specifically whether set-theoretic /
constraint-based inference could match or exceed Elle's
classification power. E1–E12 produce useful test inputs; E13 is
the experiment that answers the original question.

**Why divergent.** Elle uses graph-cycle-detection on a constructed
DSG. E13 uses constraint satisfaction over a symbolic encoding.
Trade-offs: Elle is operational, E13 is declarative. Elle is
item-level, E13 admits predicate-level reasoning natively. Elle
returns a category, E13 can return a category *and* a count of
compatible orderings (uncertainty quantification). Elle is
production-mature; E13 is a research probe of how far the
declarative angle can go.

**Fast-fail probe (~2–3h).** Encode the 6 hand-typed textbook
fixtures in `fixtures/textbook_anomalies.py` (Long Fork, Write Skew,
Read Skew, G2-item, Lost Update, G1a) into the E13 encoding and ask
the inference oracle to classify each. The encoding *must* return
the documented verdict (`violates: SI / SER / RC` etc.) on every
fixture. **Kills the experiment** if any fixture is misclassified —
the encoding is unsound, restructure before scaling. Also kills it
if the encoding takes more than ~30s to classify a 4-tx fixture —
the SMT cost won't scale.

**Success criteria.**
- *Minimal:* the encoding correctly classifies all 6 textbook
  fixtures; basic queries (RC / SI / SER certification) return the
  expected verdicts on the canonical write-skew skeleton.
- *Strong:* on a corpus of Jepsen-public histories, E13 agrees with
  Elle on ≥ 95% of cases. On the disagreements, E13 produces
  the more precise verdict (e.g., predicate-level distinction Elle
  misses, or a model-count where Elle gives a category). At least
  one history exists where E13's quantitative output (1 forced
  order vs N free orders) is a sharper statement than Elle's
  category.
- *Negative is success:* on the corpus, E13 systematically
  disagrees with Elle in a way that traces to a real *Elle bug* or
  an under-specification in the consistency models — that's a
  publishable finding either way.

## Reframing note

E13 reframes the project. The original conference question — "can
set theory go further than Elle's graph algorithms on the Adya
inference problem?" — is what E13 directly tests. The earlier
experiments (E1–E12) are now best understood as *infrastructure for
E13*: workload generators (E1–E5, E7) provide candidate histories
for the inference oracle to classify; differential SUT testing
(E11) provides observations to feed into E13; impossible-state KB
(E8) and model counting (E9) are precisely the kind of sub-routines
E13 will compose. The skeptical-review discipline (red-team) and
oracle-fidelity work (LEGAL_BUT_DEGENERATE, write-persistence)
ensure E13's input observations are honest.

This is the experiment that justifies the project. The others
support it.

## Sequencing & priority

Three tiers, reshaped after critique. The big change: E7, E10, E12
are explicitly *post-POC research directions*, not weekend
experiments. Tier 2 entries are now gated by their fast-fail probes —
do the probe first, only commit weekend effort if it passes.

**Tier 1 — Foundation (weekend-scale, unblocks everything else).**
- E1 — encoding + harness. Gated by its own probe (validate that
  Hamming-on-predicates is a real proximity metric).
- E5 — motif catalog (small extension of E1's encoding).
- E9 — analytic ceiling. Gated by its own probe (CNF blowup check).

**Tier 2 — Divergent generators (probe first, then commit).**
- E3 — tracer-bullet local search. Probe: locality clustering test.
- E4 — MCMC. Probe: subsumed by E3; if E3 passes, basin connectivity
  test also required.
- E6 — happens-before DAG. Probe: hand-built skeletons antichain
  correlation.
- E2 — solver portfolio (model-shape diversity framing). Probe:
  same-query model comparison across Z3/cvc5/Yices.
- E8 — impossible-state KB. Probe: single-class pruning rate test.
- E11 — differential SUTs. Probe: Postgres-vs-SQLite observability
  test.

**Tier 3 — Post-POC research directions (do not chase in weekend).**
- E7 — manifold learning. Premise (smooth boundary on discrete
  combinatorial space) is a research bet, not an experiment.
- E10 — Elle cross-check. Tooling-blocked + alternate encoding is
  multi-week work.
- E12 — multi-clock theories. Thesis-chapter-scale formalization,
  needs cluster tooling we don't have.

**Recommended first cut (weekend, ordered).**
1. E1 probe (~1h). Gates everything.
2. E1 minimal end-to-end. ~1 day.
3. **Red-team review of E1** (~30–45 min). Required before declaring
   E1 validated. See `scripts/red-team-prompt.md`. If KILLS,
   restructure before continuing.
4. E5 minimal — encode the 6 motifs, validate against
   `fixtures/textbook_anomalies.py`. ~half day.
5. **Red-team review of E5** (~30 min).
6. E9 probe (~1h) → E9 minimal if probe passes. ~half day.
7. **Red-team review of E9** (~30 min).

If steps 1–7 land cleanly *and* time remains, pick **one** Tier-2
experiment by running its probe. Each Tier-2 experiment requires its
own red-team review post-Strong-success.

**Honest scope assessment.** The original plan was ~3× too ambitious
for a weekend. After this restructuring it's still ambitious — Tier 1
alone is a real weekend, and any Tier 2 work is bonus. Treating Tier 3
as research directions (not experiments) recovers honesty without
losing the breadth claim.

## Cross-cutting concerns

These are structural issues that affect multiple experiments at once.
They are *not* probe-able away — they need design decisions made
before any experiment writes its first record.

### Structural issues surfaced by the critique

- **The unweakened-SUT problem (resolved).** Originally SQLite-only
  meant any "Strong" criterion would depend on a deliberately-weakened
  proxy whose weakening level was itself the threshold knob. Resolved
  by the SUT pivot above: PostgreSQL `REPEATABLE READ` (= SI) permits
  write skew, lost update, and read skew under documented spec — real
  anomalies, no injection needed. SQLite remains as a negative control
  to catch encoder false-positives.

- **Encoding-vs-SUT-bug confound.** When SMT says "anomaly" and
  Elle / SUT says "no", three things could be wrong: encoding,
  oracle, SUT. PLAN.md acknowledges this for E10 but the same
  confound dominates E1, E5, E11. Without an independent ground truth
  every disagreement is ambiguous. `fixtures/textbook_anomalies.py`
  is the partial mitigation — every encoding must classify the
  6 hand-typed fixtures correctly before anything else is trusted.

- **Compute-budget unit (decided).** Wall-clock seconds on this Mac,
  with no other heavy load and CPU governor pinned. Z3-call count
  logged as a secondary diagnostic. Justification: local compute is
  effectively free, so wall-clock is the only honest cross-method
  metric; per-call rates can hide solver-cost differences.

- **Run-record format (decided).** JSONL, one line per run,
  append-only. Schema: `{run_id, git_rev, encoding_hash, experiment,
  solver, seed, skeleton_id, history, verdict, timing_ms, z3_calls,
  notes}`. SQLite for E8's impossible-state-class KB (hash-keyed
  lookups). Parquet via pyarrow only if any analysis crosses
  ~100K rows.

- **SUT choice (decided — replaces the buggy-proxy plan).**
  - *Negative control:* **SQLite SERIALIZABLE** — stdlib, well-tested,
    expect zero anomalies. Validates the encoding doesn't false-positive.
  - *Positive SUT:* **PostgreSQL `REPEATABLE READ`** — in Postgres ≥ 9.0
    this is full Snapshot Isolation per the docs. SI permits write
    skew, lost update, and read skew, so we get real anomalies under
    a documented spec, not injected ones. Eliminates the unweakened-SUT
    confound the critique surfaced.
  - *Differential second:* **PostgreSQL `SERIALIZABLE`** (SSI / Cahill's
    algorithm). Should *not* exhibit the SI-only anomalies, so under
    our SI oracle it looks like a negative control — useful in E11
    for vendor-vs-vendor checks.
  - *Optional later:* Hermitage's curated test cases as ground-truth
    sanity check across SUTs.

- **Threshold defensibility.** The numeric thresholds (≥2× hit rate,
  ρ ≥ 0.3, AUC ≥ 0.7, ≥25% pruned, etc.) are unjustified bars. They
  should be either pre-registered (commit to them in writing before
  running anything, no post-hoc tuning) or replaced with effect-size
  CIs. Otherwise the experiments are arbitrarily tunable post-hoc and
  the "Strong" criterion becomes whatever number was hit.

- **Statistical power vs weekend scope.** Weekend-scale runs (≤30
  skeletons, hundreds of histories) cannot statistically distinguish
  1.5× from 2× hit-rate at 95% CI for rare events. Either accept a
  much smaller effect threshold, or expand scope beyond a weekend.
  Don't claim results that the sample size can't support.

### Skeptical-review discipline (red-team)

Every experiment that produces a result — strong success, weak
result, null, or negative — must be subjected to a red-team review.
The red-team is a *context-free* adversarial agent that attempts to
*disprove* the experiment's conclusion through code mutations and
observation. See `scripts/red-team-prompt.md` for the reusable
persona; invoke a fresh `general-purpose` agent with that template
plus an experiment-specific context block.

The review applies symmetrically:

- For **positive results**, the agent attacks the framing — looks
  for inflated magnitudes, unfair comparisons, vacuous solver
  steps, or oracles that rubber-stamp.
- For **null / negative results**, the agent attacks the
  infrastructure — injects known signals to verify the test could
  have caught them, swaps in looser detectors, checks statistical
  power. A null that survives this gate is informative; a null that
  collapses under it was guaranteed by tooling, not by absence of
  effect.

**What "validated" requires:**
- ≥ 4 mutation classes attempted from the prompt template's catalog.
- Red-team agent failed to **OVERTURN** the conclusion.
- **WEAKENS** verdicts trigger an honest restatement *before*
  validation; the weakened conclusion must still be defensible.
- **OVERTURNS** verdicts mark the experiment "conclusion artifactual"
  — the result must be redesigned or restated entirely before
  re-running.

**Output:** `RED_TEAM_<TAG>.md` at the project root, one per experiment.

**Why this is non-negotiable:** the L5 review (see `RED_TEAM_E1.md`)
overturned the original "20× SMT-guided" framing on a single mutation
(the SMT solver's `check()` result was being discarded). The
restatement landed at "5× over a structurally-aware baseline," which
re-validated only after a follow-up commit that put Z3 actually in
the design loop. Symmetrically, when an experiment reports "no
effect," the red-team must confirm the experiment could have caught
an effect if one existed — otherwise the null tells us nothing.

### Engineering hygiene

- **Reproducibility.** Every campaign must record solver version,
  random seeds, encoding hash, and SUT build hash. Disagreements
  between experiments are uninteresting if we can't reproduce them.
- **Solver timeout policy.** Default 5s per query. On timeout, fall
  back to random for that slot and log it. Never block the campaign.
- **Encoding hygiene.** All experiments share `model.py`. When an
  experiment needs a variant encoding, it forks `model.py` rather
  than mutating it — so we can A/B encodings the same way we A/B
  generators.
- **Negative results count.** Most experiments above name what a
  *negative* result teaches. Preserve that — write up negative
  outcomes the same way as positive ones.
