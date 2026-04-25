# Red-team review of L5 results

The original red-team subagent hit a rate limit mid-run; this report
was completed by the orchestrator with the same adversarial brief.
All mutations were run in throwaway scripts under `/tmp/`; the live
codebase was not modified. The Postgres tests used the
`jepsen_smt_redteam` database (sibling of `jepsen_smt_test`) per the
red-team brief's isolation guidance.

## Methodology

Five mutations attempted, each designed to falsify a specific aspect
of the team's L5 success claims. Each ran a tiny E1 (n=10–20 per
method) against the original implementation and the mutated variant,
on PostgreSQL `REPEATABLE READ` only (the SUT where the headline
appears).

## Mutations attempted

### Mutation A: is the SMT solver actually doing work?

- **What I changed:** bypassed the `SIEncoding.build + check()` step in
  `witness_skeleton` entirely; returned the structural template
  directly.
- **Hypothesis if claim is real:** dropping the SMT validation should
  reduce hit rate or skeleton diversity, because Z3 was supposedly
  shaping the histories.
- **Hypothesis if claim is artifactual:** results identical — Z3 is
  decoration, not guidance.
- **What actually happened:** identical results. SMT-validated 20/20
  with 9 distinct skeletons; template-only (no Z3 validation) 20/20
  with 9 distinct skeletons.
- **Verdict:** **KILLS the "SMT-guided" framing.** The Z3 call inside
  `witness_skeleton` discards its `check()` result and the skeleton is
  returned regardless. The structural template (2 txs, shared reads,
  disjoint writes) is producing all the leverage; Z3 is being called
  but its output is unused.
- **Note:** Z3 *is* used in the template's key-choice step
  (`write_skew_template`), but on a trivial 4-integer-in-{0,1,2}
  problem that any Python permutation generator could solve. The
  *interesting* claim — that the SI encoding directs the
  generation — is empirically false.

### Mutation B: is the oracle doing real work?

- **What I changed:** monkey-patched `oracle.classify` AND
  `campaign.classify` (the campaign module imports `classify` directly,
  so both bindings need patching) to always return `LEGAL_SI`, then to
  always return `WRITE_SKEW`.
- **Hypothesis if claim is real:** results swing wildly — LEGAL_SI
  collapses all hit rates to 0; WRITE_SKEW inflates random's hit rate.
- **What actually happened:** original 0/10 random, 10/10 SMT.
  always-LEGAL_SI: 0/10, 0/10. always-WRITE_SKEW: 10/10, 10/10.
  Restored: 0/10, 10/10.
- **Verdict:** **SUPPORTS the oracle.** The classifier is genuinely
  classifying. (First attempt monkey-patched only `oracle.classify` and
  saw no change — that was a methodology bug, not an oracle finding.)
- **Note:** The oracle isn't rubber-stamping. It really inspects the
  observation and emits a verdict that controls the metric.

### Mutation C: does the result depend on actual concurrency?

- **What I changed:** rewrote `run_postgres` so each transaction
  COMMITs (or rolls back) before the next BEGIN — purely sequential
  execution, never two transactions in flight.
- **Hypothesis if claim is real:** SMT-witness drops to ~0; concurrency
  is what materialises the anomaly.
- **What actually happened:** SMT-witness 10/10 → 0/10. Random 0/10 →
  2/10 (small structural false-positive rate in the oracle, see Note).
- **Verdict:** **SUPPORTS the concurrency claim.** The 100% hit rate
  vanishes without concurrent execution.
- **Note:** Random's 2/10 sequential is interesting — it suggests the
  oracle has a small structural-only false-positive rate when an
  observation matches the write-skew shape but the SUT actually ran
  things serially. Worth a follow-up: tighten the oracle's
  `_saw_other_write` to also check timestamps, or cross-validate
  against PG's transaction status.

### Mutation D: is the random baseline strawmaning the comparison?

- **What I changed:** added a "smart random" baseline that always
  produces 2-tx, 2-reads + 1-write skeletons (still random keys,
  still no Z3, still uniform op kinds within those constraints).
- **Hypothesis if claim is real:** SMT still beats smart-random at
  similar magnitude.
- **Hypothesis if claim is inflated:** smart-random closes most of the
  gap.
- **What actually happened:** uniform-random 1/20 (5%); smart-random
  5/20 (25%); SMT-witness 20/20 (100%). The honest ratio is **4×**
  over a structurally-aware baseline, not 20× over a uniform-random
  baseline.
- **Verdict:** **WEAKENS the headline.** The 4× ratio still beats the
  pre-registered 2× criterion, so "Strong success" survives, but the
  flashy "20×" number is mostly an artifact of how primitive the
  original random was. The honest writeup is: "structural targeting
  beats minimal structural awareness by 4×."
- **Note:** Smart-random would close the gap further with another
  small change (force *disjoint writes* to dodge WW-conflict aborts on
  PG-RR). Did not run that — but I'd predict it lands closer to 50%
  hit rate, taking the SMT advantage to ~2×.

### Mutation E: how diverse are the SMT-witness skeletons?

- **What I changed:** counted distinct `encoding_hash` values across
  the 20 SMT-witness records vs the 20 random records (from the
  unmutated original L5 run).
- **Hypothesis if SMT explores broadly:** ~20 distinct hashes for
  both methods.
- **What actually happened:** SMT 9 distinct of 20; random 20 distinct
  of 20.
- **Verdict:** **WEAKENS the diversity claim** (which wasn't a stated
  Strong-criterion claim, but was implied by the framing). The
  "100% hit rate" reflects 9 skeletons each run multiple times by
  the SMT generator — not 20 different skeletons each independently
  hitting. Random covered more skeleton-space.
- **Note:** Combined with Mutation A, this is consistent: the
  template-driven SMT generator has a small enumerable output space
  (a handful of valid (a,b,c,d) key assignments under K=3) and cycles
  through it.

## Bottom line

The team's "Strong success" claims survive in their *technical*
formulation:

- **E1 hit rate ratio ≥ 2×** — passes (4× over smart-random; 20× over
  uniform-random).
- **Encoder is not false-positive on SQLite/SSI** — passes (Mutations
  B and C confirm the oracle and harness are doing real work).
- **E5 per-motif targeting** — not directly attacked but the Mutation
  A finding makes the targeting result trivial: it's templates, not
  Z3, doing the targeting.
- **E9 ceiling computed** — not attacked here; would require an
  independent enumeration to validate.

But the *framing* claims do not survive:

- "**SMT-guided generation**" is misleading at best. The Z3 call in
  `witness_skeleton` discards its result; the structural Python
  template produces all the leverage. Mutation A is empirically clean.
- "**20× ratio**" overstates the comparison. The honest version is
  4× over a baseline that is one structural hint smarter, and likely
  ~2× over a baseline with two hints.
- "**Diversity**" of SMT-witness skeletons is half that of random
  (9 vs 20 distinct).

### Recommended honest restatement

> Structural templates targeted at known SI anomaly motifs (write
> skew, G2-item) produce histories that exhibit those anomalies on
> PostgreSQL `REPEATABLE READ` 4× more often than a random baseline
> with comparable structural awareness, and never produce false
> positives on SQLite SERIALIZABLE or PostgreSQL SERIALIZABLE. The
> SMT solver is currently used as a key-choice oracle on a trivial
> integer-domain problem; the SI encoding's witness-validation step
> is invoked but its result is discarded, so it adds no information
> to the generated skeletons. The next milestone for the
> "SMT-guided" claim is to make Z3's output actually direct the
> structural choices — e.g. by treating op kinds and key choices as
> symbolic variables Z3 fills in subject to a witness predicate,
> rather than hard-coding the structure in Python.

### Specific code changes that would put the SMT claim back on track

1. In `witness_skeleton`, *check* the result of `enc.solver.check()` and
   reject the skeleton if the encoding is unsat. (Currently a no-op.)
2. Make the skeleton structure (op kinds, op count, key assignments)
   genuinely symbolic in `SIEncoding`, with the witness predicate as
   the sole constraint — let Z3 invent the structure rather than
   handing it one.
3. Add a "structural-aware random" baseline alongside uniform random,
   so the comparison reports both ratios and the honest one is
   prominent.
