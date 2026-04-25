# Red-team review of E11

## Methodology

Reproduced E11 baseline (23 unique skeletons; PG RR = 22 write-skew + 1 g2-item; SQLite SER and PG SER = 23 legal-si). Mutated oracle and harness behavior, replayed E11 skeletons against synthetic SUTs, and audited transaction abort behavior on each real SUT to test whether the "verdict-divergent results perfectly match SI-vs-SER" claim is actually evidence about isolation strength or about something more trivial.

## Mutations attempted

### Mutation A: Oracle vacuity — always-LEGAL_SI
- **What I changed:** `classify(obs)` returns `OracleResult(Verdict.LEGAL_SI)` unconditionally.
- **Hypothesis if conclusion is real:** SUTs should still produce *some* divergence — at minimum, errors/abort details would differ.
- **Hypothesis if conclusion is artifactual:** All-legal verdicts collapse the differential pattern and the "23/23 expected" claim disappears.
- **What actually happened:** All three SUTs reported 23x legal-si. Script printed "WEAK: SUTs always agreed; nothing to test differentially." 0 divergence.
- **Verdict:** SUPPORTS — the framework correctly notices and reports vacuous outcomes.
- **Note:** Oracle isn't bypassing detection; the divergent pattern depends on the oracle.

### Mutation B: Oracle vacuity — always-WRITE_SKEW
- **What I changed:** `classify(obs)` returns `OracleResult(Verdict.WRITE_SKEW)` unconditionally.
- **Hypothesis if conclusion is real:** Pattern would invert/collapse.
- **What actually happened:** All three SUTs reported 23x write-skew. "WEAK: SUTs always agreed."
- **Verdict:** SUPPORTS — the script's divergence-counting logic isn't tricked.
- **Note:** Restored cleanly.

### Mutation C: SUT pre-flight (sentinel)
- **What I changed:** Wrote a probe that creates a sentinel row in each backend and reads it back; also queried `current_setting('transaction_isolation')` for PG sessions.
- **Hypothesis if conclusion is real:** Three distinct backends, two distinct PG isolation levels, all confirmable.
- **What actually happened:**
  - SQLite sentinel = `'sqlite'`, PG sentinel = `'postgres'` (each visible only in its own DB).
  - PG version: PostgreSQL 16.13.
  - PG transaction isolation queries returned `'repeatable read'` and `'serializable'` respectively.
- **Verdict:** SUPPORTS — three SUTs are genuinely distinct and PG's two iso levels are correctly applied.
- **Note:** This rules out the "we accidentally hit the same DB" failure mode.

### Mutation D: PG SSI fidelity audit
- **What I changed:** Re-ran each of the 23 skeletons against PG SERIALIZABLE and inspected `obs.aborted` and `obs.error`.
- **Hypothesis if conclusion is real:** SSI should fire on these write-skew/g2-item-targeted skeletons, producing 40001 errors.
- **Hypothesis if conclusion is artifactual:** No SSI errors → harness silently swallows them or never triggers SSI.
- **What actually happened:** 23/23 PG SER runs aborted exactly 1 transaction with `could not serialize access due to read/write dependencies among transactions`. 23/23 PG RR runs aborted 0 transactions.
- **Verdict:** WEAKENS — SSI is fidelity-correct, but the framing "PG SER classifies legal-si on every run" is misleading. The 23/23 legal-si verdict on PG SER is *not* PG saying "this history is legal under SI"; it's the harness aborting one transaction on every run, after which the oracle (correctly) refuses to detect a write-skew because both txs aren't committed. The conclusion's framing makes PG SER sound like it's certifying histories; what's actually happening is it's *rejecting* the workload at COMMIT time, every single time.

### Mutation E: SQLite harness fidelity (BEGIN IMMEDIATE)
- **What I changed:** Replayed each E11 skeleton on SQLite and inspected the abort reason.
- **Hypothesis if conclusion is real:** SQLite reports legal-si because both txs ran concurrently and SQLite's isolation prevented the anomaly.
- **Hypothesis if conclusion is artifactual:** SQLite blocks one tx at BEGIN — never executes its ops — so "legal-si" is trivial.
- **What actually happened:** 23/23 SQLite runs failed at `begin tx1: database table is locked`. Tx1 never executed a single op on SQLite, ever. Verbatim error from each: ``begin tx1: database table is locked``.
- **Verdict:** OVERTURNS the "isolation strengths in practice" framing for SQLite specifically. The SQLite verdict on every E11 skeleton is determined by its writer-lock behavior, not by any isolation guarantee. The harness's `BEGIN IMMEDIATE` plus shared-cache `:memory:` setup means tx1 fails to start whenever tx0 is going to write. SQLite's "23/23 legal-si" tells us nothing about whether SQLite implements SERIALIZABLE — the framework would emit identical results if SQLite were implementing READ UNCOMMITTED, because tx1 never runs.
- **Note:** Comment in `harness.py` line 78 acknowledges "BEGIN IMMEDIATE acquires write lock", but the report claims this distinguishes isolation strengths.

### Mutation F: Deliberately broken SUT — canned reads
- **What I changed:** Wrote two synthetic SUTs:
  - `run_broken`: returns 0 for every read, no aborts.
  - `run_lying`: returns the *other* tx's write value for every read, no aborts.
- **Hypothesis if conclusion is real:** Oracle should detect that these SUTs are inconsistent with any legal SI history; verdicts should look obviously wrong.
- **Hypothesis if conclusion is artifactual:** Oracle just reads off skeleton structure, so canned reads produce the same verdicts as the real PG RR.
- **What actually happened:**
  - `run_broken` (canned 0): `{'write-skew': 22, 'g2-item': 1}` — *identical* to PG RR.
  - `run_lying` (returns other tx's writes): `{'legal-si': 23}` — same as PG SER and SQLite.
- **Verdict:** OVERTURNS the framing "the framework cleanly distinguishes the three SUTs' isolation strengths in practice." A SUT that does no database work whatsoever, just returns 0 to every read, is verdict-indistinguishable from PG RR. The oracle's anomaly detection is essentially a pure function of (a) skeleton structure and (b) whether all txs committed. The SUT's actual behavior contributes almost nothing.
- **Note:** Restored cleanly.

### Mutation G: Skeleton-structure determinism check
- **What I changed:** Inferred the structural target (write-skew vs g2-item) from each skeleton's static read/write keys, then correlated with PG RR's verdict.
- **Hypothesis if conclusion is real:** Verdict reflects observed reads, not just skeleton structure.
- **What actually happened:** Perfect correlation. 22/23 skeletons satisfy the structural write-skew predicate (shared reads + disjoint writes + bilateral antideps); all 22 → write-skew. 1/23 satisfies only g2-item (cross writes); → g2-item. Verdict is fully determined by skeleton structure.
- **Verdict:** WEAKENS — combined with mutation F, this confirms the verdict labels are "type of anomaly that the *generator* designed for", not "anomaly the SUT produced."

### Mutation H (reasoning-only, derivable from D+E+F): Why "23/23 expected" is ~tautological
- PG RR commits both txs (23/23 confirmed in mutation D-related audit).
- PG SER aborts one tx via SSI (23/23 in mutation D).
- SQLite aborts one tx via BEGIN IMMEDIATE locking (23/23 in mutation E).
- The oracle returns LEGAL_SI whenever any tx is aborted, otherwise it follows skeleton structure (mutation F+G).
- Therefore, given the skeletons designed to admit anomalies under SI: any SUT that commits both → write-skew/g2-item; any SUT that aborts ≥1 → legal-si. The "23/23 expected pattern" is the joint outcome of "PG RR commits, PG SER and SQLite don't", which is a *degenerate* differentiation — it would also be produced by a hypothetical SUT that randomly aborts a transaction half the time.

### Mutation I: Counting cross-validation
- **What I changed:** Read the JSONL directly: 90 records / 3 SUTs / 23 unique encoding_hash. Five skeletons appear duplicated (encoding_hash collides across the 30 generated trials).
- **What actually happened:** 
  - Trials: 30 (matches `-n 30`).
  - Unique skeletons: 23 (the team correctly de-duped).
  - For every duplicated hash, all duplicates produced identical verdicts on the same SUT (no within-hash inconsistency).
- **Verdict:** SUPPORTS — the "23/23" count is correct.
- **Note:** A minor framing nit: the team ran `-n 30` and got "23/23 of 23 unique" — it would be clearer to say "5 skeletons happened to be regenerated; we have 23 distinct designs." But this is cosmetic.

## Bottom line

**WEAKENED, with one piece OVERTURNED.**

The conclusion has three implicit components, attacked separately:

1. **"23/23 produced verdict-divergent results"** — TRUE. Audit reproduces. Oracle is functioning. Three SUTs are distinct backends. (Mutations A, B, C, I.)

2. **"perfectly match the expected SI-vs-SER pattern"** — TRUE BUT TRIVIAL. The pattern is fully explained by: (a) the *generator* hands the oracle skeletons whose structure already encodes the anomaly type, and (b) PG RR commits both txs while PG SER and SQLite each abort one. Once you know the abort behavior, the verdicts follow mechanically without the SUT's read values mattering. A canned SUT that returns 0 for every read produces verdicts identical to PG RR (Mutation F).

3. **"the framework cleanly distinguishes the three SUTs' isolation strengths in practice"** — OVERTURNED for SQLite, WEAKENED for PG SER.
   - SQLite: tx1 fails at `BEGIN IMMEDIATE` with `database table is locked` on 23/23 runs. SQLite's "isolation strength" is never tested; a writer lock prevents concurrency. (Mutation E.)
   - PG SER: SSI fires correctly (40001 on 23/23) but the conclusion's "legal-si" framing obscures that PG SER is *aborting* the workload, not certifying it. (Mutation D.)
   - The differential framework is essentially detecting *"does this SUT abort one tx in a 2-tx writer-conflict workload?"* That's a useful signal, but it isn't really "SI vs SER" — it conflates SI vs SER with "fine-grained MVCC vs coarse locking" and with "rollback at COMMIT vs rollback at BEGIN."

A specific counterexample to the conclusion: replace the SQLite harness with a stub that always reports both txs committed and reads = 0. The differential framework reports SQLite has SAME isolation strength as PG RR (write-skew on 22/23). Replace the PG SER harness with a stub that always returns the other tx's write value for every read. The framework reports PG SER has SAME isolation strength as the original (legal-si on 23/23). The framework cannot distinguish a real SUT from a fabricated one.

**Recommendation for the team:** the conclusion should be qualified to "the framework distinguishes SUTs by their abort behavior on writer-conflict workloads, which correlates with isolation strength but is not a direct test of it." The SQLite result in particular needs a different harness setup (e.g., deferred transactions, journal_mode=WAL, or genuine readers) before any claim about its isolation can be made from this experiment.
