# CRITIQUE_E13 — adversarial review

**Role:** hostile but rigorous. Goal: the strongest available case against the project's E13 claims as written in `FINDINGS.md`, `STATUS.md`, `PLAN.md`. A neutral writeup is being produced in parallel; this one does not balance.

**Evidence:** `FINDINGS.md`, `STATUS.md`, `PLAN.md`, `thesis.md`, `RED_TEAM_E13_ROUND2.md`–`ROUND13.md`, `RED_TEAM_PREDICATE_C.md`, `src/jepsen_smt/inference.py`, `src/jepsen_smt/elle_bridge.py`, `scripts/elle_bridge/src/elle_bridge/classify.clj`, `scripts/e13_*`. Live measurement against the working tree (Python in `.venv`). No tracked files modified.

---

## 1. The "constraint-solving" framing is rhetorical; the artifact is operational MVCC bookkeeping with Z3 as a topological-sort engine

**Steelman.** `FINDINGS.md` opens with a clean falsifiable thesis and answers it "yes" with a 47-case boundary corpus, a 120-case generated corpus, two property tests, and a 13-round red-team loop. That is good experimental hygiene.

**Attack.** Tally what `src/jepsen_smt/inference.py` actually does:

- Lines 53–235: ~180 lines of Python helpers implementing PostgreSQL row-state semantics (UPDATE-no-op-on-absent-row, DELETE sentinels, INSERT lifecycle, sentinel-leak validation, "full key universe" union). Zero Z3.
- `check_rc` (240–396): 156 lines, **does not call Z3 at all**. RC is a hand-coded reachability check.
- `check_si` (401–689): the SMT formula is per-tx integer `start[i]`, `commit[i]`, `Distinct(...)`, plus per-pair WW-conflict (one `z3.Not(z3.And(...))`) and per-read most-recent-writer disjunctions. The dominant Z3 idiom is `s.add(z3.BoolVal(False))` — flat unsat assertions used to short-circuit cases already decided by Python (lines 498, 504, 507, 613, 645, 724, 751, 821, 826, 829, 944, 972, 1038, 1043, 1046).
- `check_ser` and `check_strict_ser` are near-duplicates with `pos[i]<pos[j]` instead of `start[i]<commit[j]` plus real-time edges.

What Z3 is solving is "given per-tx integer positions, does a total order exist consistent with these per-read disjunctions?" That is a topological-sort problem, replaceable with a hand-rolled SAT-over-permutations or even Tarjan SCC over the same Adya DSG Elle constructs. The novel parts are (a) PG row-state semantics (engineering, also done by `closed-predicate`), (b) open-universe predicate evaluation point-wise via `predicate_matches` (engineering, no SMT theory of predicates), and (c) one universal-over-keys property compiled to ground Z3 clauses after Python eagerly enumerates `_full_key_universe`.

**Sharpened weakening.** E13 is an Adya-style operational checker in Python with existential commit-position search delegated to Z3. The "set-theoretic / SMT" framing is a stylistic choice. Both approaches compute properties of the same Adya graph; there is no paradigm cleavage the project closed.

---

## 2. The "13 rounds, 12 bugs caught" arc is the bug-tail of one architectural choice, not convergence

**Steelman.** 13 sequential adversarial rounds, 12 with a real bug, R13 as convergence + two scaled property tests. Unusually disciplined for a weekend-scale project.

**Attack.** Cluster the 12 bugs:

| Cluster | Rounds | Count |
|---|---|---|
| PG row-state semantics | R3, R5, R8 | 3 |
| DELETE-sentinel hygiene | R1, R4, R6 | 3 |
| Predicate-read per-key iteration domain | R7, R10, R11, R12 | **4** |
| Other (SQL injection, RYOW) | R2, R9 | 2 |

Eleven of twelve fixes split into three tight clusters. The last cluster especially is four consecutive rounds applying band-aids until R11 makes the structural fix (`_full_key_universe`), then R12 finds R11's fix had a fifth missing source (cross-tx-touched keys), then R13 declares "no new bug" *one day later* — git log: `acdc709 Round 12` and `90131ca Round 13` are both 2026-04-27.

R12's writeup explicitly admits the lattice property test is "structurally blind" to uniform-inflation bugs and R13's response is to add a *second* property test (relabel differential) targeting that specific shape. **That is not convergence.** That is "we have a property test for the family we last found a bug in." R13's section 5 names exactly the type of analysis a determined attacker would attempt next ("is there any other source of relevant keys?") and dismisses three candidates by argument from "the property test would have caught it." But the property tests don't have universal coverage — R12 just demonstrated this.

**Sharpened weakening.** "13 rounds, convergence" is doing more rhetorical lifting than it deserves. Half the rounds chased one architectural defect. The R13 "convergence" rests on absence-of-a-14th-bug after 24 hours under one specific attack methodology — much less than "the encoder is correct."

---

## 3. The "scaled" property tests are 95–97% vacuous

**Steelman.** "10 000+ random cases through each of two property tests, 0 violations." Mutation tests confirm some detection power: 8/1000 differentials when R12's fix is reverted.

**Attack.** I replicated the lattice property test's verdict distribution at 10 000 cases (10 seeds × 1 000 cases) using `scripts/e13_lattice_property.py:random_skeleton`/`random_observation` exactly as written:

| Verdict shape (rc, si, ser, sser) | Count | Share |
|---|---|---|
| `(False, False, False, False)` — all reject | 6 124 | 61.2% |
| `(True, True, True, True)` — all accept | 3 603 | 36.0% |
| `(True, False, False, False)` | 177 | 1.8% |
| `(True, True, True, False)` | 96 | 1.0% |
| **Non-trivial verdicts** | **273** | **2.7%** |

The lattice invariant `accept(strict-SER) ⊆ accept(SER) ⊆ accept(SI) ⊆ accept(RC)` is **vacuously preserved by 9 727 of the 10 000 cases**. The OOR-canonicalization differential is similar: 10 000 paired runs, **63.5% all-reject and 31.8% all-accept**, leaving ~470 cases (4.7%) where the verdict shape can differ at all.

The "20 000+ random cases" headline corresponds to **~543 cases that actually exercised the lattice boundary across both tests**. The mutation rate `8/1000 differentials` is conditional on the vacuous-dominated distribution; the rate conditional on a non-trivial verdict is ~8/47 ≈ 17%.

**Sharpened weakening.** Property tests are mass quantity, low quality. The honest restatement: ~543 informative trials, not 20 000. The "regression guard" claim should be downgraded accordingly.

---

## 4. The PL-2L-vs-`closed-predicate` "value-vs-membership phantom" disagreement is a definitional preference dressed as coverage

**Steelman.** `FINDINGS.md` makes a careful narrow claim: under `:true`, two predicate-reads in the same tx returning different `(k, v)` value-sets is RC under E13 and strict-SER under `closed-predicate`. The argument: Adya PL-2L requires per-tx snapshot consistency.

**Attack.** Three problems:

1. **Not a coverage gap; a different definition.** `RED_TEAM_PREDICATE_C.md:67` explicitly states that `closed-predicate` "implements VSet(P) inference exactly as Adya defines it." Both are Adya-faithful, modeling different anomaly classes. E13 enforces SI's snapshot property over predicate result-sets; `closed-predicate` enforces predicate dependency edges. These are complementary checks. Calling E13 "strictly stronger" because it catches one class is symmetric: `closed-predicate` catches `G-single`-on-predicate cases that E13 does not produce as a named anomaly. The framing is one-sided.

2. **The example is intra-transaction and presupposes the harness records two reads of the same predicate.** Real applications using `SELECT *` rarely repeat the same predicate within one tx; it's textbook construction. The "in real DB use this matters" claim (`FINDINGS.md:107`) cites no real-world incident.

3. **The "Adya PL-2L aligns with E13" claim conflates SI's snapshot rule with PL-2L's predicate-dependency rule.** PL-2L is about `→p` and `←→p` edges in the DSG; the intra-tx-two-reads-disagree case is enforced by SI's snapshot axiom (a different rule). The claim "E13 implements PL-2L; Elle does not" (`FINDINGS.md:52`) is a stretch — `closed-predicate` does implement Adya's full predicate-dependency formalism (per `PREDICATE_C.md:67`). Different properties, both sound; neither subsumes the other.

**Sharpened weakening.** A peer reviewer would write: "E13 enforces SI's snapshot property over predicate result-sets; `closed-predicate` enforces predicate anti-dependency edges. Each catches a class the other misses. Calling either 'strictly stronger' is a category error."

---

## 5. The 280×–1449× speedup is a JVM-startup artifact

**Steelman.** E13 at 3.5 ms/case vs Elle at 5.1 s (with JVM startup) or ~900 ms (amortized). 280× would matter in a CI loop.

**Attack.** Three issues:

1. **Corpus is 12 cases, ≤3 transactions each.** `FINDINGS.md:154` admits "the boundary corpus has ≤3-tx histories... The crossover point is empirical and unmeasured." Real Jepsen workloads classify hundreds of transactions per history.

2. **I measured E13's scaling directly.** Cycle UNSAT cases: 4-tx in 4 ms; 40-tx in 51 ms (cubic-ish in `n_txs` from quadratic WW-conflict clauses). SAT cases requiring real solver work: 8-tx/4-ops/5-keys = 36 ms; 32-tx/6-ops/16-keys = **1 459 ms** — already three orders of magnitude past the headline 3.5 ms before crossing into anything resembling production scale. At 48 transactions cost is dominated by Python `_full_key_universe` and `_writers_of_key` enumeration, not Z3.

3. **The Elle baseline is inflated by an obvious fixable.** `elle_bridge.py:_run_bridge` spawns a fresh `java -jar` per call; even `classify_batch` re-serializes JSON and rebuilds Elle history per call inside Clojure. Anyone seriously comparing the algorithms would call Elle in-process. The 280× isn't measuring graph-cycle vs constraint-solving; it's measuring Python+Z3 vs subprocess+JSON+JVM-Elle.

**Sharpened weakening.** On larger histories E13's measured cost grows fast enough that the crossover with in-process Elle plausibly arrives well below realistic Jepsen scales. The honest version is "on tiny histories where Elle's JVM cold start dominates, E13 is faster"; that is not a publishable advantage for an isolation oracle.

---

## 6. The "open-universe / arbitrary predicates" differentiator is a translator gap, not an inference-power gap

**Steelman.** ~88% of fuzzer cases hit `cp = unsupported` because the bridge translator only handles `:true`, `[:= N]`, `[:mod M T]` plus R5's canonicalization.

**Attack.** Two issues:

1. **The 88%-unsupported figure is a bridge-side limitation.** `scripts/elle_bridge/src/elle_bridge/classify.clj:127–166` is the translator; it explicitly rejects everything that isn't equality-shaped. `elle.closed-predicate` itself is *not* limited to equality (per `PREDICATE_C.md:81`). A bridge that materialized `range`/`neq` predicates by enumeration over the observed value space would close most of the gap. That work is not done. "E13 handles predicates Elle can't" is overclaiming; the precise statement is "E13 handles predicates the bridge translator can't yet translate."

2. **E13's "open universe" is finite at runtime.** `inference.py:213–235` (`_full_key_universe`) enumerates a finite key set: `range(n_keys) ∪ observed-result keys ∪ own-touched ∪ cross-tx-touched`. Every encoder builds Z3 constraints over those concrete keys; predicates over an unbounded universe are evaluated point-wise against the finite set. The "open-universe" label distinguishes E13 from `closed-predicate`'s explicit `init` op enumerating the universe — a UX/API difference, not an algorithmic one.

**Sharpened weakening.** A serious comparison extends the translator. Until then, the ratio of "cp = unsupported" verdicts is an indictment of the bridge, not of `closed-predicate`. "We are the only oracle for arbitrary predicates" reads as "we are the only oracle the project has wired up."

---

## 7. The three "Elle-vs-E13 disagreements" each favor a different model — none favor constraint-solving

**Steelman.** `FINDINGS.md:266–286` honestly enumerates three: `:all`-value-phantom, lost-row, intra-tx WRITE-after-DELETE.

**Attack.**

1. **Value-phantom under `:all`** — definitional preference (§4).
2. **Lost-row anomaly** — `r(k)=NULL` after a committed `w(k,100)`. E13 says "no consistent model"; Elle accepts. This is a malformed observation; *both* classifiers are wrong about a different thing. E13's correctness here is not a derivation from constraint-solving — it is `inference.py:269–274`, an explicit hand-coded conditional. A two-line patch to Elle would do the same.
3. **Intra-tx WRITE-after-DELETE** — E13 follows PG; Elle follows abstract Adya. *Different SUTs, not different inference powers.* Pointed at MySQL where WRITE-after-DELETE behaves differently, Elle is right and E13 is wrong. The "matches the SUT we're testing" framing ignores SQLite portability — E13's PG-isms hard-coded into the encoder are a regression vs Elle's abstract model.

**Sharpened weakening.** None of the three divergences are wins for the constraint-solving paradigm over graph-cycle inference. They are wins for "this project enforces extra properties Elle did not enforce by default." A two-line Elle patch closes #2; #1 is definitional; #3 reduces portability.

---

## 8. The boundary corpus is a regression test, not a benchmark

`scripts/e13_boundary_map.py` is 47 hand-built cases, **grown one-case-at-a-time over the 13-round loop** (`FINDINGS.md:241`: "Boundary corpus expanded from 12 → 47 cases over the loop, each new case locking in a specific round's witness"). No test-train split. Every case was added because it was the case the previous round just fixed; E13 hits 47/47 by construction.

The corpus is built from the same author's understanding of Adya as the encoder. When the encoder and the corpus disagree, the corpus is edited or labeled "documented divergence with Elle." There is no externally-anchored ground truth. Hermitage (cited in `FINDINGS.md:289–293` as future work) is not used. 47 cases is small; Elle's own published test suite is in the hundreds.

**Sharpened weakening.** "47/47" should be read as "the encoder is consistent with the corpus the encoder was developed against." The Hermitage / Adya-test-corpus / Jepsen-public-history experiments are all unrun.

---

## 9. The most damaging earlier red-team finding (bridge-asymmetry) has not been re-litigated

`STATUS.md` 2026-04-26 documents that the bridge had been *throwing away per-transaction real-time information*, so Elle was working from a flattened view; "the 'graph algorithms can't reach this conclusion' framing was misattributing a harness-pipeline asymmetry to a fundamental algorithmic gap." The headline shrank from 27/30 to 24/30 disagreements after the patch.

**This is not retired by the 13-round arc.** Those 13 rounds attack `inference.py`, not the bridge. There is no published audit confirming the *current* bridge presents Elle with evidentially-equivalent input. Specifically:

- `closed-predicate` requires an explicit `init` op enumerating the universe (`classify.clj:215–235`); it enumerates `range(0, max-key+1)` minus inserted keys.
- E13 enumerates the universe dynamically per `_full_key_universe`, which includes cross-tx-touched OOR keys.
- These are *not the same universe*. Cross-bridge fairness is questionable.

**Sharpened weakening.** Every "E13 disagrees with cp" verdict has a third hypothesis alongside "E13 right" or "cp right": "E13 saw stuff cp didn't." The current bridge has not been audited for the asymmetries that the 2026-04-26 review found in the previous bridge.

---

## 10. The thesis was reframed — `thesis.md` is no longer an honest description of the artifact

`thesis.md` is unambiguously about *generating directed fuzz inputs that find SUT bugs faster than random* (Thesis line 23). Every `thesis.md` success criterion is about finding bugs in PG. `STATUS.md:301–312` documents that the original "20× over random" claim collapsed under red-team review to ~5× over a fairer baseline, and that the SMT solver was found to be *along for the ride, not steering the workload* — fixed only later by rebuilding the generator.

`PLAN.md:629` rebadges E1–E12 as "infrastructure for E13" — graceful, but the project still presents E1 elsewhere as a strong success without `thesis.md`'s success criteria. Anyone reading `thesis.md` first and `FINDINGS.md` second is reading two papers; the second does not include the original thesis's success criteria.

**Sharpened weakening.** The most-cited public artifact (`thesis.md`) makes claims the rest of the project does not deliver at the original strength. The pivot to E13 was a partial defeat dressed as a reframing.

---

## 11. The comparison set is bilateral

Only baselines are Elle's `rw-register` (no predicates) and `closed-predicate` (restricted). Notably absent: a hand-rolled cycle-detection variant of `inference.py` (would isolate "Z3 or just a cleaner spec?"); a direct SMT-LIB encoding through cvc5/Yices2 (would cross-check E13 — E2's portfolio is for `model.py`, not `inference.py`); Elle invoked in-process (kills the performance-comparison artifact). Without any of these the comparison is bilateral and "constraint-solving pushes past graph-cycle" is over-strong relative to evidence.

---

## What would change my mind

Concrete experiments / data that would defeat each criticism, ordered easiest-to-hardest:

1. **§3:** Re-run the lattice property test conditional on `(rc,si,ser,sser) ∉ {all-True, all-False}` and report the inversion rate over the *informative* slice. If 0/543 holds at 95% CI, the regression-guard claim survives — with a much smaller denominator, honestly stated.
2. **§1:** Implement a hand-rolled cycle-detection variant of `inference.py` (no Z3) with the same row-state semantics. If E13 still wins on some axis the cycle variant cannot match, the SMT framing earns its keep.
3. **§4:** Cite a published Jepsen incident where the value-phantom-under-`:all` case was load-bearing in flagging a real SUT bug.
4. **§5:** Run E13 and Elle (in-process JVM, no subprocess) on histories with 100, 200, 500, 1 000 transactions. Report end-to-end time. If E13 still wins at 1 000, the speed claim becomes interesting.
5. **§6:** Extend the bridge's `translate-predicate` to handle `neq`/`gt`/`lt`/`range` by enumeration over observed values. Re-run the diverse corpus. If "cp = unsupported" drops below 20% and E13 still strictly subsumes `closed-predicate` on the rest, the differentiator survives.
6. **§7:** Apply a one-line patch to Elle to reject NULL reads after a committed write of the same key. If Elle then matches E13 on the lost-row case, "stricter against malformed observations" collapses to a config knob.
7. **§8:** Run E13 against Hermitage's full curated corpus and the published Jepsen `elle.test` fixture set. Independent ground truth, no test-train leakage.
8. **§9:** Fresh red-team agent, no exposure to rounds 1–13, two weeks budget, different attack catalog (concurrency graphs, real-time edges, abort interleavings, predicate-language stress, harness-bridge mismatches). Convergence claims survive only if no new bug-family appears.
9. **§10:** Audit the bridge end-to-end. Construct paired observations where E13 and `closed-predicate` see *bit-identical* evidence. Re-run the head-to-head; report disagreements on equivalent input.
10. **§11:** Re-run E1's directed fuzzing experiment with the current infrastructure and `thesis.md`'s success criteria. If it now hits, the original thesis is rehabilitated.

---

## Bottom line

**Genuinely settled:**

- E13 is a careful, type-correct implementation of an Adya-with-PG-row-state isolation oracle in Python with Z3 doing topological-sort search.
- The 13-round loop genuinely improved the encoder; 12 real bugs, several of which (R3 MVCC last-wins, R5 UPDATE-no-op, R6 sentinel collision) any production user would want.
- On 47 hand-built cases the encoder agrees with the textbook verdicts. On the in-language subset it agrees with Elle's `closed-predicate`.

**Genuinely contested:**

- That the artifact demonstrates "constraint-solving pushes past graph-cycle inference." The constraint solver is a topological-sort engine; the rest is operational MVCC bookkeeping. The framing is rhetorical.
- That the property tests are scaled regression guards. They are mostly vacuous; ~543 of 20 000 random cases exercise the lattice boundary.
- That E13 is "strictly stronger" than `closed-predicate`. It enforces a different property; both are sound under their own definitions.
- That the 280×–1449× speedup matters. Measured on 3-tx histories where JVM startup dominates; E13's cost grows fast enough to flip the ranking on realistic-size histories.
- That R13 is convergence. It is "same-day audit, no new bug found, two property tests catching the families the audit was scoped against."

**What the project should do, in priority order:** (a) run Hermitage-grade independent benchmarks (§8); (b) measure end-to-end at 100+ transactions (§5); (c) audit bridge symmetry (§9); (d) replace the convergence narrative with a falsifiable claim about coverage of specific bug families (§2); (e) restate `FINDINGS.md`'s "strictly stronger" claims as "enforces an additional property" (§4, §7).
