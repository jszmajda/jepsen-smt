# CRITIQUE_H14_DEMO — adversarial review

**Role:** hostile context-free reviewer. Strongest available case against
the H14 end-to-end demo and the ghost-family / probe-ranker substrate
underneath, as documented in `FINDINGS.md` (Chapter 3),
`PLAN_E13_GUIDER.md`, `HYPOTHESES.md` (H11–H14a), and live code in
`src/jepsen_smt/ghost_family.py`, `src/jepsen_smt/experiment_guider.py`,
`scripts/h14_aphyr_demo.py`, `scripts/h14_aphyr_demo_regression.py`.
A neutral writeup is being produced in parallel; this one does not balance.

**Evidence:** the files above; live measurement against the working tree
(Python in `.venv`); `RED_TEAM_H14_APHYR_DEMO_R3_PRIME.md` read but not
trusted; `CRITIQUE_E13.md` for shape.

---

## 1. The "narrowing" is the candidate enumerator narrowing itself; PG provides no information beyond candidate-selection

**Steelman.** Headline: `family_size 3 → 1`, `H 1.585 → 0.000` in one
closed-loop iteration against real PostgreSQL. The pipeline runs
end-to-end: `extract_ghost_family` → `propose_probes` → snapshot-aligned
schedule → `run_postgres_scheduled` against PG-RR → `extract_probe_value`
→ retroactive merge → re-extract. R3' verified PG returns 0 literally,
a no-op-merge mutation fails the regression, and alternate PG returns
yield different but sound families. That is real plumbing.

**Attack.** The retroactive merge calls
`_modify_observation_with_ghost_pin` (`h14_aphyr_demo.py:456`). That is
*the same primitive* `extract_ghost_family` already uses internally to
enumerate candidates (`ghost_family.py:467`). I ran the workload
**without calling PG at all**:

```
pinned = _modify_observation_with_ghost_pin(obs, snapshot_tid=0,
                                            op_idx=0, key=2, candidate=0)
fam    = extract_ghost_family(pinned, value_space={0,...,200,None})
# -> family_size=1, free={}, forced={(0,0):0, (0,2):0}
```

The `family_size 3 → 1` collapse comes from picking one candidate out of
`{0, 200}` — both already enumerated by the extractor *before any probe
runs*. PG's round-trip selects which pre-enumerated candidate to commit
to. The "narrowing" is the enumerator dropping its own alternates.

The asymmetry is sharper against the demo's own alternative,
`attach_probe_observation` — the helper E2' added precisely because R2
flagged that the in-process simulation did not match schedule semantics
— which models the probe as a *fresh transaction* with `r(2) = 0`:

```
fresh-probe-tx merge (r(2)=0 attached as new tx T3):
  family_size = 6   (UP from 3)
  free        = {(0,k=2): {0, 200}}   (unchanged)
  report_level: serializable          (DOWNGRADED from strict-ser)
```

Attaching `r(2)=0` as a separate tx produces *more* SER orders, not
fewer, and narrows the (T0, k=2) ghost not at all. That is the
semantically honest reading of "we ran a probe on PG and observed
key 2 = 0." Retroactive-prepend gets a different answer because it
pretends the probe's read happened *inside T0 at op_idx=0*, where SI's
snapshot rule propagates the constraint.

**Sharpened weakening.** The closed loop is plumbing around a
candidate-elimination step that does not need PG. PG disambiguates
which of N pre-known candidates is committed; it does not produce a
constraint the SMT encoder did not already have. "The family narrows
under real-PG observation" elides that the framework had already
reduced the family to a closed list of two, and the database returned
a label.

---

## 2. The retroactive-prepend merge is a narrative device that rewrites history

**Steelman.** `_modify_observation_with_ghost_pin` was derived in E1'
(R1 finding F1): a synthetic READ at `op_idx=0` of the snapshot tx,
before any of T0's writes, so under SI/SER the prepended read takes
T0's snapshot by construction. R3' verified PG's PG-RR semantics
(snapshot pinned at the first statement) make the probe's snapshot
bit-identical to T0's given the snapshot-aligned schedule. Derived,
not hacked.

**Attack.** Two issues.

1. **It is a different transaction at run time.** PG executes a separate
   tx (tid=3, begin/op/commit). The merge throws away tid=3 and prepends
   the read into T0's op list — a tx that already committed. The
   resulting `Observation` is not a description of any schedule PG
   executed; it is a counterfactual asking "what if T0 had also
   executed `r(2)` at op_idx=0?". Soundness was verified for *this
   workload, this schedule, this isolation level*. R3' Observation O-3
   admits the helper was not tested on workloads where T0 has its own
   writes. The demo works because T0 is read-only.

2. **The merge is an assertion, not a merge.** R3''s alternate-PG-return
   audit:

   | PG return | family_size | levels        |
   |-----------|-------------|---------------|
   | 0 (real)  |           1 | all PASS      |
   | 200       |           2 | all PASS      |
   | ABSENT    |           0 | (no history)  |
   | 75        |           0 | all FAIL      |

   R3' reads this as "merge is sound under all plausible PG returns."
   Read it again: a probe returning `ABSENT` is real evidence at a
   snapshot-aligned point, and the framework says "no consistent
   history." A probe returning `75` is real evidence and the framework
   reports an isolation violation across all four levels. Both cases
   refuse to update the prior — either PG is wrong (a broken database
   reported by a one-shot probe) or the framework's notion of
   consistency is too strict. The merge primitive is a *consistency
   check* with one input fixed; its three outcomes (ratify-uniquely,
   ratify-with-residual, reject) are the three branches a candidate-
   checker has, because the primitive *is* the candidate-checker.

**Sharpened weakening.** The merge is a sound-under-narrow-conditions
counterfactual rewrite, not a general way to fold probe evidence into
an observation. Its three counterfactual behaviors are the branches of
a candidate check, with one input fixed by PG.

---

## 3. The headline `family_size = 3` is real, but its quantitative meaning is over-sold

**Steelman.** `count_ser_orders` reports 3 as an exact blocking-clause
enumeration. I re-ran it: 3 is exact, not capped. The orders are
`T1<T0<T2`, `T1<T2<T0`, `T2<T1<T0`. `H = log2(3) ≈ 1.585` is correct
arithmetic.

**Attack.** Three issues.

1. **N=3, family in {1, ..., 6} = N!.** The full ambiguity space is six
   permutations; four are excluded by the simplest possible constraint
   (T0's read of `(1,75)` requires T0 after T1). The "family of three
   stories" is leftover from a domain of six after subtracting one
   obvious constraint. The framing "ghost-family characterization"
   suggests an algebraic structure; the reality is "two of six
   permutations are excluded; please pick one."

2. **`family_size` and `free_versions` are not the same thing.** The
   headline tracks both. The R3' adversarial 2-free-position case ends
   at `free=0, family_size=2` — convergence on `n_free=0` despite
   `family_size>1`. The two quantities are not even monotonically
   related. R3' Observation O-2 admits this: a reader could misread
   "family fully resolved" as `family_size=1`. The narrowing headline
   lives on `H = log2(family_size)`; convergence gates on `n_free=0`.
   Different metric, different stop condition.

3. **Shannon-entropy framing is decoration.** `H_before` is literally
   `math.log2(family_size)` when known (`experiment_guider.py:181-187`).
   The "info gain" of a probe is the same: `log2(m)` for `m` candidates.
   No probability distribution over candidates is ever measured;
   `experiment_guider.py:170-187` itself flags this as "uniform
   assumption" and "best-effort approximate estimate, NOT a lower bound."

**Sharpened weakening.** "family_size 3 → 1, H 1.585 → 0.000" is the
same number twice. Shannon framing is rhetorical; the quantity is
integer cardinality of a small enumerated set.

---

## 4. "Aphyr-equivalent" does not survive transposing `mod` to `range`

**Steelman.** The vocabulary lacks `mod`; the docs name `range` as
"structurally equivalent" and the demo uses `('range','v',50,100)`.
R3' hand-walked PG-RR semantics on this specific schedule.

**Attack.** `mod` and `range` differ in a load-bearing way.

1. **`mod` density.** `n % 2 = 0` is satisfied by half the integers.
   Every unobserved key with any value has a 50% prior of being a
   ghost. The ghost set is dense, large, structured by parity.
   Aphyr's example is interesting *because* every key is plausibly
   a ghost.

2. **`range(50,100)` rarity.** A 50-element interval in `[0, 2^64)`
   matches a vanishing fraction of the integer universe. The
   auto-derived value space (`ghost_family.py:_auto_value_space`)
   collects only values *referenced in the observation* plus
   `{0, 1, ABSENT}`. Demo workload: `{0, 25, 50, 75, 100, 200, None}`
   — seven values. The "open universe" is a closed list pre-narrowed
   by the observation's own writes.

3. **Ambiguity is artificial under `range`.** `(T0, k=2) ∈ {0, 200}`
   because T2 wrote 200 to key 2. The candidate space is
   `{init_value, written_value}`. With `mod`, an unobserved key could
   hold many values consistent with the predicate returning empty —
   the ambiguity is genuinely open. With `range`, the candidate set
   is small and shaped entirely by what other transactions wrote. The
   `enumeration_budget=50` is never approached.

**Sharpened weakening.** The demo runs on a workload whose ambiguity
is finite and small by construction. Aphyr's `mod` example would
exercise the open-universe machinery the project claims to enable;
`range` collapses to two enumerated alternates already named by the
observation. "Aphyr-equivalent" is brand transfer.

---

## 5. PG-RR-only is not a footnote; it is the foundation

**Steelman.** `FINDINGS.md` documented limitation #4 names this. The
R3 cycle is open: the experimenter tried PG-RC first, found it didn't
narrow, and the red-team's diagnosis "PG-RC has no snapshot to
propagate" was accepted. Honest scope-narrowing.

**Attack.** Honest scope-narrowing has a cost. The original hallway
question and Aphyr's "Paranormal Forms" brief are not framed in terms
of "find one SUT and one isolation level where SI's snapshot rule
constrains a probe." They are framed cross-database, cross-isolation,
cross-anomaly. The H14 demo:

- one database (PostgreSQL 17.6);
- one isolation level (REPEATABLE READ);
- one workload shape (1 read-only tx + 2 single-op write txs);
- one probe type that worked end-to-end (point-pin);
- one snapshot-alignment helper hand-coded for this workload's read-only
  T0 (R3' O-3: "for workloads where T0 has writes... I did not test");
- one iteration depth that converged (1 for headline; 2 for the
  reviewer's synthetic adversarial case).

The demo is an existence proof on a five-element specification, not a
working framework.

**Sharpened weakening.** "A closed loop on one workload at one
isolation level on one database with one probe type." Describing it
as "an experiment guider for predicate-bearing isolation testing"
overstates by orders of magnitude.

---

## 6. The 29/29 cross-validation is a tautology

**Steelman.** "extract_ghost_family cross-validates against `classify`
on 29/29 predicate-bearing boundary cases" appears in `FINDINGS.md`
(closing section) and in HYPOTHESES H12 as SUPPORTED-with-evidence.

**Attack.** Read the code:

```python
# ghost_family.py:563-564
base_verdict = classify(obs, timeout_ms=timeout_ms)
consistent_with = dict(base_verdict.per_model)
```

`consistent_with` is literally `dict(classify(obs).per_model)`. The
cross-validation asserts `family.consistent_with == classify().per_model`.
This is `X == X`. It cannot fail except via a `dict.copy` bug. Any
bug in the API's actual interesting work — `forced_versions`,
`free_versions`, `per_level`, `family_size` — is invisible.

R1 itself flagged this in S2 ("detection power on `consistent_with` is
real" — the mutation it catches is "flip a level," obviously caught by
an equality check). The 29/29 is on the trivially-true sub-property.

**Sharpened weakening.** "29/29" is a unit test that `dict.copy()`
works. The forced/free/per-level decomposition — the actual contract
— has no per-case ground truth recorded against any external oracle.

---

## 7. The probe ranker over-sells; on the headline workload it has nothing to rank

**Steelman.** Three probe types (point-pin, predicate-split,
unresolved-point-pin); `log2(m)` info-gain scoring; R2' downgraded the
framing to "best-effort approximate, NOT a lower bound" and surfaced
an 8.2% overshoot worked example.

**Attack.** Three weaknesses.

1. **One free position, no real ranking.** The headline workload has
   one free position. The ranker emits one point-pin probe (key 2) and
   one predicate-split probe over `{0,200}` with `gain=min(log2(2),
   log2(2)) = 1.0`, equal to the point-pin's. Zero unresolved
   positions. Nothing to rank — there is one substantive choice. R3''s
   "top-1 probe collapses 100% of free positions" is over-language for
   "the only probe that could collapse the single free position did so."

2. **`log2(m)` over `m` enumerated candidates is not Shannon info.** No
   distribution over candidates is measured. The R2' overshoot example
   (4-tx workload, 2 free positions both m=2) gets 1.000 bits estimated
   vs 0.918 actual — 8.2% on a case the project chose. No calibration
   on real workloads.

3. **The ranker only sees what the enumerator pre-enumerated.** The
   free set comes from `_candidate_filter` (`ghost_family.py:345-362`):
   plausible iff predicate does not match, or ABSENT. The ranker
   targets positions and candidates the enumerator already labeled
   ambiguous. Anything outside the budget (default 50) is invisible.

**Sharpened weakening.** The ranker is `argmax over an already-
enumerated free set` plus an entropy-flavored label. On the demo
workload there is one substantive option; "ranker chose well" is
degenerate.

---

## 8. The "mutation kills the regression" claim is a one-bit test

**Steelman.** R3' mutated the merge to `merged_obs = obs` and the
regression failed with `convergence_reason='no_progress'`. Real
executed mutation-kill — not vacuous.

**Attack.** The regression checks six fixed integers plus a string.
A no-op merge fails iter-1 narrowing; but any mutation that
*coincidentally produces a singleton family in one iteration* passes:

- A merge that always sets `(T0, k=2)→0` regardless of PG's actual
  return would pass.
- A merge that drops the probe but writes `family_size=1` would pass.
- A bug that crashes only on workloads with `n_free > 1` would pass
  silently — there is no `n_free > 1` case in the regression suite.

The probe-evidence pathway (does the merge actually use the PG
return?) is not exercised. R3' tested the one mutation it was looking
for; the regression is one specific "no narrowing" check, not a
regression suite over the merge primitive.

**Sharpened weakening.** Catches the mutation it was designed to
catch. "Pin to a hard-coded value regardless of PG" passes
undetected on the single workload the regression covers.

---

## 9. Phase 1 + Phase 2 was scheduled convergence, not discovered convergence

**Steelman.** Phase 1 produced two soundness fixes (H17, H18) with
property-test verification. Phase 2 Team E went 3 rounds + rework per
round. The hypothesis register tracks every step.

**Attack.** Same pattern as `CRITIQUE_E13.md` §2: each round found a
non-trivial bug in the previous round's fix.

- H17: R2 attempt OVERTURNED (false positives on real PG histories,
  probes 4b/7/9/11). R3 filters 1+2+3 still over-strict on 2/4 SER
  cases. R4 added filter 4 — closed with "honest residual: cases 52/53
  cp says strict-ser, encoder says ser."
- H18: surfaced *during* H16 R3 as a side-finding. R4 attempt
  OVERTURNED on three findings. R5 closed.
- Team E E1: R1 PARTIAL, five findings. E1' closed five, surfaced two
  carry-over limitations (F2', F5') still present today.
- Team E E2: R2 found three blocking issues. E2' closed three.
- Team E E3 (demo): E3 was PARTIAL. R3 red-team "accepted the
  diagnosis and *demonstrated empirically* that two changes close the
  loop." E3' implemented those two changes.

Two structural concerns. (1) No round saw the framework attacked and
pass without modification. Convergence was declared when the round
budget ran out (`PLAN_E13_GUIDER.md:204-207`: "R3 + one rework per
E_n. CAPPED → known limitation"), not when attacks stopped finding
bugs. (2) On the H14 demo specifically, the red-team *authored the
fix*: R3 didn't just attack; it specified the working architecture
(switch to PG-RR, retroactive-prepend), which E3' then implemented.
This inverts the experimenter / red-team separation. The demo
converges because a competent reviewer wrote the working code, not
because the prior implementation passed an adversarial test.

**Sharpened weakening.** Each round produced a real fix; no round
produced an unattacked clean pass. Convergence was scheduled, not
discovered.

---

## 10. Numbers reproduce, framing overshoots

**Steelman.** R3' reproduced every number literally; PG side-effects
visible in `psql`; mutation test runs; counterfactual audit covered.
More verification than most weekend research artifacts get.

**Attack.** Walk the framing claims:

1. **"End-to-end against real PostgreSQL"** — 2 PG calls, one
   workload, one isolation, one probe type, one snapshot-alignment
   helper hand-coded for this workload's read-only T0.

2. **"Family of consistent stories"** — three SER permutations of three
   transactions. Two ambiguity bits in a six-permutation space. The
   framing suggests an algebraic object; the realization is a small
   list.

3. **"Set-theoretic reasoning over predicate version-sets"** — the
   substrate is bounded enumeration of candidates with per-candidate
   encoder calls. The "set-theoretic" framing belongs to `vset.py`
   (HYPOTHESES H15: PARTIALLY SUPPORTED). The H14 demo does not invoke
   `vset.py`; it loops `_modify_observation_with_ghost_pin` in Python.
   The descriptor is inherited from a sibling module the demo does
   not call.

4. **"Targeted experiments against the real database"** — a single
   point-read at one specific instant. The "target" is a key the
   enumerator labeled ambiguous. "A capability Elle does not offer"
   technically true; what an Elle user loses is the framework wrapping
   a `SELECT * FROM kv WHERE k=2` after a known schedule.

**Sharpened weakening.** Numbers verify literal. Framing — family,
set-theoretic, experiment-guided narrowing — is an honest restatement
of what the code *does* (enumerate plausible candidates; sort them by
`log2(m)`) but overshoots what those operations *demonstrate as a
research result*.

---

## What would change my mind

One concrete data point per criticism, cheapest to hardest:

1. **§1.** Run the demo with `attach_probe_observation` (the schedule-
   faithful merge) instead of retroactive-prepend. Report whether the
   family narrows. My replication shows family_size goes 3 → 6, free
   stays {0, 200}. If schedule-faithful narrows even partially, the
   "PG provides constraint" claim is rehabilitated.

2. **§4.** Implement `mod` and re-run with `WHERE n % 2 = 0` over a
   16-key universe. If `family_size > 100` and the loop converges in
   `< log2(family_size)` iterations, "Aphyr-equivalent" earns its name.

3. **§6.** Cross-validate `forced_versions`/`free_versions` against an
   *independent* brute-force oracle (permutation × per-perm snapshot
   evaluation) on 5+ predicate-bearing corpus cases. 100% would make
   the cross-validation non-trivial.

4. **§3.** Find a workload where `n_free=0` but `family_size>1` and
   describe what distinguishes the remaining orderings. The R3'
   adversarial 2-free-position case ends at `family_size=2` post-
   convergence; if those two orderings are evidentially distinct,
   they should be probe candidates.

5. **§7.** Construct a workload where point-pin and predicate-split
   have materially different gains (e.g. 1.0 vs 2.5 over a 4-element
   free set). Show the ranker picks the higher-gain one and that
   it resolves more.

6. **§8.** Add three mutations: (a) merge hard-codes 0 ignoring PG;
   (b) merge writes wrong key; (c) snapshot-alignment degrades to
   after-all-commits. Verify each fails the regression.

7. **§5.** Run on CockroachDB / YugabyteDB / MySQL-RR and report
   whether the helper produces a snapshot-aligned probe and whether
   the family narrows. If PG-RR-coded, retitle limitation #4
   "PostgreSQL-REPEATABLE-READ-only."

8. **§2.** Construct a workload whose probe-PG-return is neither
   SI-consistent nor a hard violation but a third value that should
   update uncertainty without ratifying or rejecting. Show the merge
   updates accordingly. If every PG return ratifies-or-rejects, the
   merge is a candidate check.

9. **§9.** Fresh red-team agent (no exposure to rounds 1–3),
   one-week budget, against the H14 substrate and demo. If no new
   substantive finding emerges, convergence becomes plausible.

10. **§10.** Ask an Elle-trained reviewer: "what could you not learn
    about this database from running the same schedule through Elle's
    `closed-predicate` and inspecting the verdict?" If "nothing
    distinguishable," the comparative framing must be restated narrowly.

---

## Bottom line

**Genuinely settled:**

- Plumbing runs end-to-end against PG. Numbers reproduce literally.
- `_modify_observation_with_ghost_pin` is a sound primitive under SI/SER
  for prepending a synthetic snapshot read on a read-only target tx.
- The substrate (ghost_family.py, experiment_guider.py) is type-correct.
- H17 and H18 were real soundness gaps; both are now closed.

**Genuinely contested:**

- That the demo demonstrates "narrowing by real-PG observation."
  Narrowing is achievable without PG via candidate enumeration in
  `extract_ghost_family`. The schedule-faithful alternative
  (`attach_probe_observation`) narrows nothing on the headline workload
  (replication: family_size 3 → 6).
- That the demo is "Aphyr-equivalent." `mod` and `range` exercise
  different parts of the substrate; structural shape ≠ behavioral
  equivalence.
- That `family_size=3` measures more than "permutations of 3 txs
  consistent with one predicate-read result." Shannon framing dresses
  `math.log2(integer count)` as channel coding.
- That "29/29 cross-validation" validates substantive output. It
  validates `dict.copy()`.
- That the ranker ranks. On the headline workload it has one
  substantive choice.
- That Phase 2 R3 is convergence rather than schedule. Each round's fix
  was found by the next round's red-team; on E3 the red-team authored
  the fix.

**Priority for the project:** (a) replace the PG-side narrowing claim
with the schedule-faithful narrowing claim — and if that narrows
nothing on the headline workload (replication says it doesn't),
restate limitation #4 as headline rather than footnote; (b) implement
`mod` and re-run with Aphyr's literal example; (c) add a forced/free
ground-truth cross-validation that is not a tautology; (d) measure
ranker behavior where it actually ranks; (e) state PG-RR-only and
read-only-T0-only as headline limitations.
