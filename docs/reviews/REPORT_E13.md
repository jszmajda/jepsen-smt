# REPORT_E13 — Clinical review of the E13 set-theoretic isolation inference oracle

**Reviewer's role:** neutral methods/results/discussion review.
**Scope:** the E13 system as it stands at git revision `ebfc4d8` (`STATUS: journal the 13-round red-team convergence on E13`, 2026-04-27) and the closed-out test artifacts that ship with it.
**Out of scope:** advocacy, synthesis with parallel reviews, or recommendations on whether the work is publishable.

## 1. Abstract

E13 is a Z3-based oracle that takes an observed transaction history (skeleton plus per-operation observed reads, abort flags, and optionally per-transaction wall-clock start/commit times) and reports the strongest of four consistency models the history is consistent with: read-committed (RC), snapshot isolation (SI), serializable (SER), or strict-serializable (Strict-SER). The encoding is implemented in `/Users/jess/src/jepsen-experiemnt/src/jepsen_smt/inference.py` (approximately 1163 lines). The system was tested against Jepsen's two checkers (`elle.rw-register` and `elle.closed-predicate`) via a Clojure bridge (`/Users/jess/src/jepsen-experiemnt/scripts/elle_bridge/src/elle_bridge/classify.clj`, 322 lines), a 47-case hand-built boundary corpus, a 120-case generated phantom corpus run end-to-end against PostgreSQL in `REPEATABLE READ` and `READ COMMITTED` modes, and two property tests (lattice monotonicity, OOR-relabeling differential) exercising more than 10 000 random observations each. The project documents three classes of disagreement with Elle that survive 13 rounds of adversarial review and reports E13 as at least as strict as `closed-predicate` on every translatable case examined, with a strictly larger predicate language. The work is a weekend-scale POC; performance scaling, externalised benchmarks, and bridge translator coverage are explicit limitations.

## 2. System under review

### 2.1 What E13 is

E13 is the project's "central-thesis experiment" (PLAN.md §E13, `/Users/jess/src/jepsen-experiemnt/PLAN.md:527-628`): given an *observed* history rather than a generated workload, decide which Adya-style consistency level the observation is consistent with by constructing an SMT formula and asking Z3 for a satisfying model. This contrasts with Elle's approach of building a Direct Serialization Graph (DSG) and looking for cycles.

### 2.2 Inputs and outputs

The input is an `Observation` (`/Users/jess/src/jepsen-experiemnt/src/jepsen_smt/harness.py:27-48`) containing:

- a `Skeleton` (a list of `Transaction`s, each a sequence of `Op`s of kind `READ`, `WRITE`, `INSERT`, `DELETE`, `PREDICATE_READ`, or `ABORT`, plus a declared key universe size `n_keys`);
- `reads`: per-`(tid, op_idx)` value or `None`;
- `predicate_reads`: per-`(tid, op_idx)` list of `(k, v)` rows;
- `aborted`: per-tid Boolean;
- `start_ns` / `commit_ns`: optional per-tid wall-clock times;
- optional `final_state`.

The output is an `InferenceVerdict` (`/Users/jess/src/jepsen-experiemnt/src/jepsen_smt/inference.py:33-38`) holding `strongest_consistency` (one of the four model names or `None`), a per-model Boolean dictionary, and per-model failure notes.

### 2.3 The four consistency checks

The `LATTICE` (`/Users/jess/src/jepsen-experiemnt/src/jepsen_smt/inference.py:1136-1141`) walks strict-SER → SER → SI → RC, returning the strongest passing model.

- **RC (`check_rc`, `inference.py:240-396`)**: no global ordering; each observed read must be satisfied by initial state, an own preceding write, or some committed writer's effective value. Implements universal RYOW (round 9).
- **SI (`check_si`, `inference.py:401-689`)**: per-tx Z3 integer `start[i]` and `commit[i]` with `Distinct` domain; reads must come from the most-recent committed write before `start[i]`; concurrent committed transactions may not share a writing key (WW-conflict prevention, including INSERT/DELETE).
- **SER (`check_ser`, `inference.py:694-900`)**: Z3 integer `pos[i]` per tx, distinct, range `[0, N)`; each read must be the most-recent preceding writer in `pos`-order.
- **Strict-SER (`check_strict_ser`, `inference.py:905-1131`)**: SER plus `pos[i] < pos[k]` whenever `commit_ns[i] < start_ns[k]`. Falls back to SER if real-time evidence is absent.

### 2.4 Encoding strategy (paraphrase)

For each tx the encoding introduces O(1) integer variables; read-from is left implicit and recovered by enumerating the candidate writers and asserting "j commits before i AND no other writer of the key commits between j and i's snapshot." Predicate reads iterate a *full key universe* (`_full_key_universe`, `inference.py:213-235`) defined as `range(n_keys) ∪ observed_result_keys ∪ own_touched_keys ∪ cross_tx_touched_keys`. PG row-state semantics (WRITE-on-absent-row is a no-op) are baked into helpers `_own_preceding_write` and `_tx_effective_state` (`inference.py:74-145`). DELETE is represented by a string sentinel `"__DELETED__"` (`inference.py:50`) to avoid collisions with user values, after a round-6 fix replacing the previous `-1` int.

## 3. Comparison setup

### 3.1 Elle's two checkers via the bridge

The Clojure bridge (`scripts/elle_bridge/src/elle_bridge/classify.clj`) exposes both `elle.rw-register` and `elle.closed-predicate`. The `rw-register` path (`classify.clj:27-71`) drops all predicate reads and converts the remaining ops into Elle `:invoke`/`:ok` mop-pairs, attaching `:time` from the harness when present so Elle's realtime-graph machinery can construct real-time edges. The `closed-predicate` path translates a restricted set of predicates (`:true`, `[:= N]`, `[:mod M T]`) plus a round-5 canonicalisation for zero-width range and single-element `in_set`; predicates outside that language are flagged as untranslatable and the checker is not invoked.

### 3.2 Schedule-driven PG harness

`run_postgres_scheduled` (in `/Users/jess/src/jepsen-experiemnt/src/jepsen_smt/harness.py`) opens one connection per transaction and steps through an explicit event schedule (`("begin", tid)`, `("op", tid, op_idx)`, `("commit", tid)`). This forces specific concurrency interleavings required to produce textbook phantoms deterministically. The harness tags whether an isolation mode is `REPEATABLE READ` (= PG's SI) or `READ COMMITTED`, and records `start_ns` / `commit_ns` from `time.perf_counter_ns()` to enable strict-SER checks.

### 3.3 Translator gap (acknowledged)

FINDINGS reports approximately 88% of fuzzer cases produce `cp = unsupported` because `closed-predicate` cannot translate `neq`, `gt`, `lt`, multi-element `in_set`, or `range` predicates, nor predicates over the `'k'` field. The bridge implements only the union of cp's accepted dialect plus the round-5 canonicalisation. This means head-to-head numbers against cp are quoted only on the translatable subset.

## 4. Test suite

### 4.1 47-case hand-built boundary corpus

`/Users/jess/src/jepsen-experiemnt/scripts/e13_boundary_map.py` (608 lines, 47 `CASES.append` invocations) builds skeletons + hand-derived `Observation`s for each textbook scenario. Coverage spans:

- membership-change phantoms under translatable predicates;
- value-change phantoms under `:true`;
- predicates outside `closed-predicate`'s dialect (`neq`, `gt`, `lt`, `range`, `in_set`, predicate-on-key);
- intra-tx self-read of own writes (RYOW);
- INSERT and DELETE chains;
- aborted-tx hygiene;
- malformed result-set rows.

Each case ships with a textbook `expected` strongest-consistency verdict. Per FINDINGS, the corpus grew from 12 → 47 over the 13-round arc, with new cases pinned to specific round-N witnesses.

### 4.2 120-case generated phantom corpus

`/Users/jess/src/jepsen-experiemnt/scripts/e13_diverse_corpus.py` (310 lines) parameterises eight skeleton shapes (S1–S8) over six predicate variants. Each (shape, predicate) is run end-to-end against PG-RR and PG-RC and classified by all three checkers. Sample run records appear at `/Users/jess/src/jepsen-experiemnt/runs/e13/diverse-corpus-*.jsonl`.

### 4.3 Property tests

- **Lattice monotonicity** (`/Users/jess/src/jepsen-experiemnt/scripts/e13_lattice_property.py`, 139 lines). Asserts `accept(strict-SER) ⊆ accept(SER) ⊆ accept(SI) ⊆ accept(RC)` over randomly generated observations (skeletons up to 4 txs, 3 in-range keys plus deliberate OOR references; deliberately malformed result-sets). Detects inversion-shaped bugs (rounds 7–11).
- **OOR-relabeling differential** (`/Users/jess/src/jepsen-experiemnt/scripts/e13_relabel_differential.py`, 181 lines). Generates a pair `(sk_in_range, sk_oor)` whose op streams are identical but `n_keys` differs; semantic equivalence is preserved by requiring every non-zero key to be INSERTed by some tx. Verdicts must match. Detects *uniform-inflation* bugs invisible to the lattice test (round 12).

### 4.4 Coverage and limits

The boundary corpus is hand-derived; its expected verdicts depend on the project's interpretation of PL-2L. The diverse corpus covers eight structural shapes; broader shape-space (e.g., five-plus transaction interleavings, Hermitage's curated cases) is not present in-repo. The property tests use small skeletons (`n_txs ≤ 4`, `n_keys ≤ 3`) and uniform random sampling; they guard against known regression families rather than enumerating the input space.

## 5. Results

### 5.1 Boundary corpus (47 cases)

Per FINDINGS: E13 returns the textbook verdict on 47 / 47. `closed-predicate` returns "unsupported" on cases whose predicates fall outside its language; on the translatable subset it agrees with E13 on every case except the documented value-phantom and lost-row gaps. `rw-register` is predicate-blind on the predicate-bearing cases and defaults to the strictest verdict it cannot disprove (FINDINGS §"Mapped boundaries", lines 43–110).

### 5.2 Diverse corpus (120 cases)

PG-RR (SI): 0 phantoms detected by either checker on any of 120 runs (FINDINGS table, line 39). PG-RC: 2 disagreements remain between E13 and `cp`, both the documented value-phantom under `:all` (FINDINGS table, line 40).

### 5.3 Property tests

- Lattice monotonicity: **0 inversions** on 10 000+ random cases across seeds 1–10 (FINDINGS line 35; ROUND13.md line 21). Round 13 mutation-test (revert R12's fix) confirms detection power: 8 / 1000 differentials surface (`/Users/jess/src/jepsen-experiemnt/RED_TEAM_E13_ROUND13.md`, lines 19–21).
- OOR-relabeling differential: **0 differentials** on 10 000+ cases (FINDINGS line 36; ROUND13.md line 22).

### 5.4 Three documented Elle-vs-E13 divergences

From FINDINGS §"Documented divergences with Elle" (`FINDINGS.md:265-286`):

1. **Value-phantom under `:all`.** Two predicate reads of `:true`/`:all` in one tx return different `(k, v)` rows. E13 returns RC; `closed-predicate` returns strict-SER. Traces to a definitional difference: cp's phantom is membership-based, E13's is value-based. Both are internally consistent against their own definitions; FINDINGS argues E13's matches Adya PL-2L more tightly.
2. **Lost-row anomaly.** `r(k) = NULL` after a committed `w(k, 100)` on an initially-populated key. E13: `(none)`; Elle: `serializable`. E13 is stricter against malformed observations.
3. **Intra-tx WRITE-after-DELETE.** `delete(k); w(k, v')` chains. E13 follows PG-UPDATE-no-op semantics; Elle follows the abstract Adya WRITE.

### 5.5 Performance side-finding

FINDINGS §"Performance" (lines 132–154): on the 12-case boundary corpus, E13 totals 42 ms (≈3.5 ms/case); the Elle path totals 61.2 s including JVM startup. After amortising JVM startup (~50 s), Elle's per-case is ≈900 ms vs E13's 3.5 ms — an ≈280× per-case ratio on histories with ≤3 transactions. FINDINGS explicitly notes this is not a benchmark and the crossover point on larger histories is unmeasured.

## 6. Red-team review

### 6.1 The 13-round arc

The project records 13 sequential adversarial reviews of E13. On disk the files are `RED_TEAM_INSERT_DELETE.md` (the original INSERT/DELETE review, treated as round 1 in FINDINGS' table) and `RED_TEAM_E13_ROUND2.md` through `ROUND13.md`. Each review was run by a fresh agent given the prior round's claims and asked to overturn them via mutations and counter-examples. Twelve rounds each surfaced at least one substantive bug; round 13 introduced the OOR-relabeling property test and reported no new bug class (`RED_TEAM_E13_ROUND13.md`, line 5: "**SUPPORTS_CONCLUSION** — convergence confirmed").

### 6.2 Bug classes found

Compressed from FINDINGS §"The 13-round red-team arc" table (lines 209–223):

| Round | Bug class | Fix landed |
|-------|-----------|------------|
| R1 | pred-read encoder skipped DELETE writers | `0f86a93`, `5aabce5` |
| R2 | empty `in_set` produced illegal SQL `v IN ()` | `75b0eb4` |
| R3 | `_writers_of_key` returned first write per tx, not last | `0f86a93` |
| R4 | own-DELETE sentinel leaked through `predicate_matches` | `221f114` |
| R5 | `_own_preceding_write` did not model PG UPDATE-no-op | `6d06f1b` |
| R6 | `DELETE_SENTINEL = -1` collided with value `-1` | `f19f3f4` |
| R7 | SI/SER/strict-SER pred-read missed `predicate_matches` on observed rows | `6b200bf` |
| R8 | `v=0` on insertable key without committed inserter accepted | `d07ff47` |
| R9 | `check_rc` missed RYOW enforcement | `984752f` |
| R10 | per-key loops iterated `range(n_keys)`, missed OOR rows | `42c32d0` |
| R11 | structural fix unifying iteration domain | `2542a67` |
| R12 | cross-tx OOR keys still missing — uniform-inflation | `acdc709` |
| R13 | no new bug; convergence | `90131ca` |

### 6.3 Practical-impact taxonomy

FINDINGS §"Practical-impact taxonomy" (lines 244–263) sorts the 12 bug-finding rounds:

- **P (real PG behaviour):** R2, R3, R5, R6 — soundness gaps against well-behaved PG SUTs.
- **M (mostly synthetic):** R1, R4 — required pre-string-sentinel collisions retired by the R6 fix.
- **S (synthetic-only):** R7, R8, R9, R10, R11, R12 — only reachable via malformed observations; encoder hardening rather than soundness against well-behaved SUTs.

The split places four PG-fidelity bugs and six synthetic / adversarial-input hardening bugs. FINDINGS identifies R2–R6 as the load-bearing PG-fidelity work.

### 6.4 Convergence criterion

Round 13's argument for convergence rests on three observations (`RED_TEAM_E13_ROUND13.md`, lines 21–34):

1. The new differential property is mutation-tested for detection power before it is run forward.
2. Both property tests pass at ≥10 000 cases.
3. Six hand-crafted candidate classes targeting the round-12 blind spot (predicate-on-`k` with OOR thresholds, aborted-INSERT visibility, malformed predicate rows) all return expected verdicts.

The criterion is empirical absence of a found counter-example under a specific attack budget. It does not constitute a soundness proof.

## 7. Limitations

- **Hand-built corpus.** The 47-case boundary corpus is hand-built and its expected verdicts encode the project's interpretation of PL-2L. An externally curated corpus (e.g. Hermitage's full set, Jepsen public histories) is named as future work in FINDINGS line 290 but is not run end-to-end in-tree.
- **Property-test coverage.** The lattice and OOR-relabel tests use uniform random sampling at small skeleton sizes (`n_txs ≤ 4`, `n_keys ≤ 3`). They guard against the specific regression families rounds 7–12 surfaced; they do not establish soundness for arbitrary inputs.
- **PostgreSQL only.** The schedule-driven harness exercises PG-RR and PG-RC. SQLite serves as a structural negative control earlier in the project, not as an E13 differential SUT. Other systems (CockroachDB, MySQL, Spanner-likes) are out of scope.
- **No performance scaling.** The 280× per-case ratio is from histories with ≤3 transactions on the 12-case subset. There is no measured crossover point at higher transaction counts; Z3 encoding cost grows with `n_keys × n_txns × ops_per_tx`. Elle's graph algorithms have known polynomial bounds. (FINDINGS line 292: "The crossover point is unmeasured.")
- **Bridge translator gap.** ~88% of fuzzer cases produce `cp = unsupported` due to the restricted predicate language the bridge can translate (FINDINGS line 296). Quantitative comparisons against `closed-predicate` are valid only on the translatable subset.
- **No externalised benchmark.** No Hermitage-graded run, no standard Jepsen public-history corpus run; the test suite is internal.
- **Weekend-scale POC.** Self-described scope (FINDINGS line 310: "weekend-scale PoC that grew through a 13-round red-team loop"). The project does not claim production-grade characterisation.
- **Definitional load on disagreements.** Two of the three Elle-vs-E13 divergences (value-phantom under `:all`, intra-tx WRITE-after-DELETE) trace to definitional differences between PL-2L and Elle's operational semantics rather than to a "bug" in either system. The third (lost-row) is a strictness difference E13 imposes on malformed observations. Whether E13's framing is the correct one is itself a definitional claim.

## 8. Open questions

- **External corpus.** Would the 0-disagreement-on-translatable result hold on Hermitage's curated cases or a Jepsen public history sample? Not yet measured.
- **Performance crossover.** Where, in `n_keys × n_txns × ops_per_tx` space, does Elle's polynomial-bound graph algorithm overtake E13's Z3 encoding? Not yet measured.
- **Predicate translator extension.** Could `closed-predicate` itself be extended to handle the `neq`/`gt`/`lt`/`range`/`in_set`/predicate-on-`k` dialects E13 supports natively, or could the bridge layer materialise a finite version-set and evaluate predicates against it? Either path would shrink the cp-unsupported fraction below 88% and enable a fair head-to-head on the open-universe cases.
- **Multi-clock / distributed extension.** PLAN.md E12 and the thesis name multi-clock semantics as out-of-scope; whether E13's encoding extends cleanly to HLC, TrueTime, or NTP-skew models is not investigated.
- **Soundness proof.** The property tests are empirical guardrails. A mechanised proof that the encoding implements Adya PL-2L exactly is not attempted.

## 9. Bottom line

What the evidence supports:

- E13 returns the project's expected verdict on every one of the 47 hand-built boundary cases at the time of writing, and on the 120-case generated PG corpus its disagreements with `closed-predicate` reduce to two instances of a single documented definitional class (value-phantom under `:all`).
- Two property tests run cleanly across more than 10 000 random observations each, after a round-13 mutation test confirmed the newer test has detection power on the round-12 bug.
- A 13-round adversarial loop surfaced 12 substantive bugs across the encoder, four of which were soundness gaps against well-behaved PG SUTs; all 12 have landed fixes (commits `b11c2c5` through `90131ca`).
- E13's predicate language is strictly larger than what `closed-predicate` can translate. On predicates outside cp's dialect E13 is the only oracle in this project that returns a verdict.
- On the small histories tested, E13's per-case latency is two to three orders of magnitude lower than the Elle path; the crossover point at larger sizes is unmeasured.

What the evidence does not support:

- A soundness claim for E13 over arbitrary inputs. The property tests bound a specific family of regressions rather than prove correctness.
- A general "set theory beats graph-cycle inference" conclusion. The disagreements that survive are largely definitional (PL-2L vs membership-phantom; PG row-state vs abstract Adya WRITE), not algorithmic-power gaps in cycle detection.
- A performance claim at scale. The 280× number rests on ≤3-tx histories; the crossover is unmeasured and explicitly flagged.
- A claim that E13 finds Elle bugs. The three documented disagreements are characterised by the project as definitional, with one (lost-row) tracing to a stricter rule E13 imposes on malformed observations.
- An externalised result. The headline numbers come from in-project corpora; no independent benchmark is run.

The project's self-described framing — "set theory can push past graph-cycle inference on isolation, particularly for arbitrary predicates, value-change phantoms, malformed observations, and PG-row-state semantics" (FINDINGS line 336–338) — is consistent with the evidence presented, with the caveat that "push past" in this context means "returns a verdict where cp returns 'unsupported', and applies a different (stricter) definition on the cases where cp does return a verdict." Whether that constitutes an inference-power gain or a definitional choice is a question the present evidence does not settle.
