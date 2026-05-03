# Red-team review of H11 family demonstration

Worktree: `/Users/jess/src/jepsen-experiemnt/.claude/worktrees/agent-a40be9d7d3f63b300`
Commit reviewed: `daa425e` ("H11 family-of-DSGs demonstration")
Reviewer: hostile context-free red-teamer
Wallclock: ~45 min

## Methodology

1. Reproduced `scripts/h11_family_demo.py` — three observations classify as
   advertised. (E13: ambiguous → strict-ser PASS, A-forced → SER FAIL,
   B-anchored → strict-ser PASS.)
2. Hand-walked the DSG edges for both assignments, checked structural
   distinctness against relabelings.
3. Wrote a Z3 probe (`/tmp/probe_models.py`) that replicates the exact
   `check_ser` constraints over the ambiguous observation and **enumerates
   every satisfying serial order** the encoder admits. (n_txns=3 makes
   exhaustive enumeration trivial.)
4. Tested whether E13's "pin to A" demo really pins A by stripping
   constraints one at a time and watching the encoder escape via the
   wrinkle the experimenter flagged.
5. Built the Elle bridge uberjar (had to use `JAVA_HOME=/opt/homebrew/opt/openjdk`,
   the bundled JDK 21 lacks `L64X128MixRandom`) and ran a cp-translatable
   variant of every demo observation through `closed-predicate`.
6. Probed the experimenter's "DELETE-before-INSERT" wrinkle in isolation
   to determine if it's benign symmetry, encoder bug, or genuine over-
   permissiveness — and whether cp catches what E13 misses.
7. Tested 2-tx reduction and label permutation invariance.

## Mutations attempted

### Mutation 1: Z3 enumeration of family members for the ambiguous obs

- What I changed: replicated the exact SER encoding for the 3-tx ambiguous
  history in a standalone solver and enumerated every satisfying
  `(pos[T0], pos[T1], pos[T2])`.
- Hypothesis if claim is real: the family is **{Assignment B}** (the only
  acyclic member); Assignment A is implicit-but-unsat.
- Hypothesis if artifactual: the family is empty / has a third unexpected
  member.
- What actually happened: **two** satisfying serial orders, not one:
    - `T1 < T2 < T0` (Assignment B, the standard insert-then-delete-then-read)
    - `T2 < T0 < T1` (the wrinkle: T2 deletes a row that doesn't exist
      yet, then T1 inserts it later — `unborn` branch + `delete` branch
      both satisfied)
  Assignment A (`T0 < T1 < T2`) is correctly absent — it would form a
  cycle with T2's anti-dep on T0.
- Verdict: **WEAKENS_CLAIM**. The experimenter's "two distinct DSGs"
  framing undercounts: there's a third family member, and it's
  physically suspicious.
- Note: claim 1 (two DSGs differ in cycle structure) survives, but the
  family is bigger than the writeup suggests; one extra member is the
  DELETE-before-INSERT model.

### Mutation 2: Force Assignment A with one less constraint

- What I changed: stripped the experimenter's `T2 reads T1's row 50`
  constraint from `a_forced_skeleton`, leaving only `T1 reads-from T0`
  (which forces `pos[T0] < pos[T1]`).
- Hypothesis if claim is real: E13 still rejects (cycle survives).
- Hypothesis if artifactual: E13 escapes via the wrinkle.
- What actually happened: E13 returns SER PASS with model
  `T2 < T0 < T1`. The encoder uses the `unborn` branch (T1 ≻ T0
  trivially) AND the `delete` branch (T2 ≺ T0 with T1 ≻ T0) — the
  same wrinkle escape. Adding a 4th tx that reads T1's row at 50
  (forcing `T1 ≺ T3 ≺ T2`) **STILL** lets E13 pass via T2 < T0 < T1 < T3.
- Verdict: **WEAKENS_CLAIM**. The "pin Assignment A" construction in
  `a_forced_observation` is fragile: it requires *both* a read-from-T0
  edge into T1 *and* a read-of-T1's-row in T2 to close the cycle.
  Without the second constraint, E13 escapes via DELETE-before-INSERT.
  The experimenter flagged this in the brief but didn't explore that
  the wrinkle survives even a 4-tx reinforcement (T3 reads key 1 = 50).
- Note: this is a real over-permissiveness in E13's family relative to
  any sensible "physical realizability" semantics.

### Mutation 3: Run cp on a cp-translatable variant of the demo

- What I changed: replaced the predicate `('lt', 'v', 100)` with
  `('eq', 'v', 50)` in all three observations. Key 1's missing-row
  story is unchanged (still unborn or deleted-before-snapshot); key 0
  now also fails to match (v=0 ≠ 50). Ran all three through E13 and
  Elle's `closed-predicate` (cp).
- Hypothesis if claim 4 (operational utility) is real: cp gives a
  *different* answer from E13 — either weaker (cp can't see the family)
  or fails on the ambiguous case.
- Hypothesis if artifactual: cp matches E13 exactly.
- What actually happened:

  | Variant     | E13 strongest    | cp strongest         | Match? |
  |-------------|------------------|----------------------|--------|
  | ambiguous   | strict-ser PASS  | strict-ser PASS      | YES    |
  | A-forced    | RC (SER FAIL)    | RC (SER FAIL, G-single-item) | YES |
  | B-anchored  | strict-ser PASS  | strict-ser PASS      | YES    |

  cp produces **identical** verdicts on all three for the cp-translatable
  predicate. cp also names the anomaly (`G-single-item`) where E13
  just says "no serial order".
- Verdict: **OVERTURNS_CLAIM** for claim 4 (operational utility).
- Note: H11's writeup hedges with "Not shown intractable for Elle …
  Plausible advance is over open-universe predicates." That hedge is
  the strongest version of the claim. The actual demo as written is a
  **predicate-translator gap** demo, not a family-power demo.

### Mutation 4: Wrinkle case as a head-to-head E13-vs-cp probe

- What I changed: built the 4-tx variant from Mutation 2 (T1 reads-from
  T0, T3 reads key 1 = 50, eq predicate) and ran it through cp.
- Hypothesis if E13's family is truly the right object: E13 correctly
  passes (Assignment B is in the family), cp may also pass, may not.
- Hypothesis if E13 is over-permissive via the wrinkle: cp catches the
  cycle E13 misses.
- What actually happened: **E13 passes at strict-ser; cp REJECTS at
  SER (G-single-item).** They disagree, and cp is the stricter one.
- Verdict: **OVERTURNS_CLAIM** for the H11 framing that "the family is
  the right object." On this construction, E13's "family" includes a
  physically unrealistic DELETE-before-INSERT serial order that PG
  would never produce, and cp — which models inserts/deletes
  positionally — correctly rejects. The "family" E13 represents is
  **larger than the realizable family**; the extra members are
  spurious, not informative.
- Note: this is the most damaging single finding. It says: family-of-
  DSGs framing without a "physical realizability" constraint admits
  fake members that mask anomalies. cp is closer to right here.

### Mutation 5: Reduce to 2 transactions

- What I changed: stripped T2 (the deleter) from the demo. Left
  T0 = `pr(v<100); w(0,1)`, T1 = `insert(1,50)`.
- Hypothesis if 3-tx is load-bearing: 2-tx admits only Assignment A
  (unborn) — single member, no family.
- Hypothesis if 3-tx is scaffolding: 2-tx still distinguishes A vs B.
- What actually happened: 2-tx passes SER trivially (the only
  assignment is unborn). With no DELETE in the universe, there's no
  inserted-then-deleted-before-snapshot story, so the family
  collapses.
- Verdict: **SUPPORTS_CLAIM** — the 3-tx framing is load-bearing for
  the family-with-cycle structure.
- Note: this is a real fact, modest in size.

### Mutation 6: Label permutation

- What I changed: shifted the populated key from 0 to 5 and the
  insertable key from 1 to 7 (with `n_keys=6`).
- Hypothesis if claim is real: same verdicts.
- Hypothesis if claim depends on label structure: verdicts flip.
- What actually happened: ambiguous case still passes strict-ser;
  A-forced still fails SER. Verdicts identical to the original.
- Verdict: **SUPPORTS_CLAIM** for claim 5 generality (at least under
  label permutation).
- Note: example doesn't depend on "key 0 is special".

### Mutation 7: Probe the DELETE-before-INSERT wrinkle in isolation

- What I changed: built a 3-tx scenario where the wrinkle's
  interpretation should fail in PG semantics: T0 inserts key 1, T1
  deletes key 1, T2 reads key 1 = 50. In PG, this can ONLY happen if
  T0 ≺ T2 ≺ T1 (since T1's delete would erase the row T2 saw if T1 ≺ T2).
- What actually happened: E13 PASSES at SER. The encoder admits the
  serial order T1 < T0 < T2 (T1 deletes a row that doesn't exist yet,
  then T0 inserts, T2 reads). In PG SSI this would either abort one of
  T0/T1 due to predicate locking or, if both committed, would give T2
  a result depending on commit timestamps — but the no-op-DELETE
  reading is contestable.
- Verdict: **WEAKENS_CLAIM** to the extent that "E13's family represents
  realizable invisible-version assignments." It actually represents
  **MVCC commute-relation assignments**, which include some that aren't
  observable from PG without violating SSI's predicate-lock semantics.
- Note: documented separately below.

## DELETE-before-INSERT wrinkle: investigation as a separate finding

The experimenter flagged this honestly: "building A-forced took two
iterations because E13 admits a 'DELETE-before-INSERT' assignment for
T2/T1 that PG would never produce."

### How it works

E13's pred-read encoding (`inference.py:862-893`) builds a disjunction
over invisible-version explanations. For an insertable key with both an
inserter (T1) and a deleter (T2):

- **Unborn branch**: `pos[T1] >= pos[reader]` (no inserter committed before).
- **Delete branch**: `pos[T2] < pos[reader]` AND for every other writer m
  (here T1), `pos[m] <= pos[T2] OR pos[m] >= pos[reader]`.

The delete branch's second clause `pos[T1] <= pos[T2] OR pos[T1] >= pos[reader]`
admits a model where `pos[T2] < pos[reader] < pos[T1]` — i.e., T2 deletes
a row that doesn't exist yet, then T1 inserts it later than the reader.

There is **no global constraint** that an inserter must precede a deleter
of the same key in serial order. The encoder treats deletes of unborn rows
as no-ops.

### Is this a bug?

Three possible readings:

1. **Benign symmetry / MVCC commute**: under MVCC, a no-op DELETE on a
   nonexistent row is observationally indistinguishable from no DELETE
   at all, so it's correct to commute past the INSERT. PG does this.
2. **Encoder bug**: real systems serialize DELETE/INSERT pairs because
   serializable engines take predicate locks on DELETEs. The encoder
   should add `pos[inserter] < pos[deleter]` whenever both exist for
   the same key.
3. **Family bloat**: the family is larger than the *realizable* family
   under any specific concurrency control — so claim 4 (operational
   utility) needs a "realizability filter" the encoder doesn't have.

I lean toward **(2) leaking into (3)**: even under MVCC, if T2 issues
`DELETE FROM t WHERE k=1` and T1 issues `INSERT INTO t VALUES (1, 50)`,
serializable PG must produce a serial order in which one observes the
other's effect — and a DELETE that returns "0 rows affected" is
observable to the application. The encoder ignores this.

### Cp's behavior on the same wrinkle

cp's `closed-predicate` correctly rejects the wrinkle case (Mutation 4).
cp's lifecycle model assigns each key an inserter and treats DELETEs
positionally; it does not allow a delete of an unborn key to "absorb"
the insert. **cp is stricter than E13 here, and right.**

### Recommendation

Add a constraint at the top of `check_ser` and `check_si`:

```python
for k in keys_with_inserter_and_deleter:
    inserters = [...]
    deleters = [...]
    for ins, dlt in product(inserters, deleters):
        s.add(commit[ins] < commit[dlt])  # or pos[ins] < pos[dlt] for SER
```

Then re-run the demo. If A-forced still fails (it should; the cycle is
intrinsic) but the simpler "T1 reads-from T0 only" test from Mutation 2
also fails, that's evidence this is the right fix.

I did not apply the fix (constraint: leave repo clean). I checked that
the demo's *advertised* behavior depends on the wrinkle by constructing
the partial-A test (Mutation 2): with the fix, the partial-A test would
fail; without it, it passes spuriously. The author's "needed two
iterations" anecdote is exactly this.

## Bottom line

H11 as stated is **partially supported, mostly weakened**.

What survives:
- Two distinct DSGs (cyclic A vs acyclic B) genuinely live in E13's
  family for the ambiguous observation. (Claim 1: SUPPORTED.)
- Adding observations to pin the assignment changes the verdict
  correctly when the constraints are sufficient. (Claim 3: SUPPORTED
  with a caveat — "sufficient" is finicky because of the wrinkle.)
- The 3-tx framing is load-bearing; can't reduce to 2-tx without
  losing the family. (SUPPORTED.)
- Example is label-invariant. (Modest support for claim 5.)

What does not survive:
- **Operational utility (claim 4) is overturned.** With a
  cp-translatable predicate, cp gives identical verdicts to E13 on
  all three demo observations. The H11 demo is **not** showing
  family-power that cp lacks; it's showing a predicate-translator gap
  (`lt` is open-universe; cp doesn't translate it).
- **E13's family is OVER-permissive.** The DELETE-before-INSERT
  wrinkle puts spurious members in the family that cp's positional
  insert/delete model excludes. On a 4-tx variant (Mutation 4), cp
  catches a `G-single-item` cycle that E13 misses. cp is closer to
  right than E13 here. The "family-of-DSGs" framing without a
  realizability filter actively masks anomalies — the opposite of
  what H11 claims it should do.
- **Three family members, not two.** Z3 enumeration found
  `T2 < T0 < T1` as a third schedule the encoder admits. The
  writeup claims a 2-element family.

What's open:
- For predicates cp **cannot** translate (`lt`, range, mod-with-non-prime,
  etc.), is E13 still the right tool? Almost certainly yes — but that's
  a translator-gap argument, not a family-of-DSGs argument.
- A "realizability filter" patch to E13 (force inserter ≺ deleter of
  same key) is a small fix that would close the wrinkle and make the
  family-of-DSGs framing more defensible.

## Recommended honest restatement

Replace the H11 claim with one of:

- **H11′ (translator-gap)**: "Open-universe predicates exceed Elle's
  closed-predicate translator. E13's SMT encoding handles them; cp
  returns `unsupported`. We exhibit a 3-tx history with `pr(v<100)`
  for which E13 returns SER and cp's bridge returns
  `:elle-bridge/untranslatable`. The H11 demo is a predicate-coverage
  example."

  This is honest, accurate, and modest. It does **not** claim E13
  represents a richer object than cp; it claims E13 covers a wider
  class of predicates.

- **H11″ (negative result on family-power)**: "We tried to construct a
  history where the family-of-DSGs framing reveals operationally-useful
  detail beyond cp's verdict. We failed: cp matches E13 on every
  cp-translatable observation we tried, and on a 4-tx wrinkle case cp
  is *stricter* than E13 because E13's family includes spurious
  DELETE-before-INSERT assignments. The family object is theoretically
  natural but not (yet) operationally useful."

The current H11 writeup mixes (a) a real-and-modest fact (claim 1) with
(b) an overstated-novelty claim (claim 4). The "What this does *not*
support" section already disclaims (b), but the demo's narrative still
positions E13 favorably. After this red-team, the narrative should
reverse: cp is at least as good as E13 on cp-translatable predicates,
and strictly better on the wrinkle case.

## Specific code changes that would address findings

1. **Add inserter-before-deleter constraint in `check_ser` and `check_si`.**
   At the top of each, after building `pos` / `commit`:

   ```python
   for k in range(sk.n_keys + max_inserted_key + 1):
       ins = list(_inserters_of_key(sk, obs, k, exclude_tid=-1))
       dlt = [(j, val) for (j, val) in _writers_of_key(sk, obs, k, exclude_tid=-1)
              if val == DELETE_SENTINEL]
       for (i, _) in ins:
           for (j, _) in dlt:
               s.add(pos[i] < pos[j])  # or commit[i] < commit[j] for SI
   ```

   Run the H11 demo before and after. If the "ambiguous" case still
   passes and "A-forced" still fails, the fix is sound. If "ambiguous"
   flips to FAIL, the fix is too aggressive (because it's now ruling out
   Assignment B unnecessarily — which it shouldn't, since B has T1 ≺ T2
   already). My expectation: ambiguous still passes, A-forced still
   fails, and Mutation 2's partial-A case (which currently passes
   spuriously) now correctly fails.

2. **Expose family members.** Currently `inference.py` returns
   `(bool, str)`. Returning the satisfying serial order from Z3
   (`m.eval(pos[i])` for each `i`) would make the family observable to
   downstream code — and would have made this red-team much faster.
   This is H12's job per the writeup; flagging it here.

3. **Run the full corpus through E13 vs cp head-to-head with the
   eq/= form of every predicate.** If cp matches E13 across the board
   on cp-translatable predicates, that's a strong negative result for
   "family-of-DSGs as a richer-than-cp object." If E13 strictly
   distinguishes some cp-translatable history, that history is the
   real H11 demo and should replace the current example.

4. **Restate the demo with both an `eq` (cp-translatable) and an `lt`
   (cp-untranslatable) variant.** The lt variant is the actual H11
   value-add; the eq variant is the family-power test that cp
   tied/beat. Documenting both reveals the exact gap.

5. **Update H11_FAMILY_DEMO.md "What this does not support" section.**
   Add: "On the cp-translatable analog of this example, cp gives
   verdicts identical to E13. The family-of-DSGs object is no richer
   than cp's per-anomaly inspection on closed-predicate inputs.
   Additionally, E13's family contains a DELETE-before-INSERT serial
   order that cp correctly rejects on a 4-tx variant; this is over-
   permissiveness, not richness."

## Files relevant to this review

- Demo: `/Users/jess/src/jepsen-experiemnt/.claude/worktrees/agent-a40be9d7d3f63b300/scripts/h11_family_demo.py`
- Writeup: `/Users/jess/src/jepsen-experiemnt/.claude/worktrees/agent-a40be9d7d3f63b300/H11_FAMILY_DEMO.md`
- Encoder under attack: `/Users/jess/src/jepsen-experiemnt/.claude/worktrees/agent-a40be9d7d3f63b300/src/jepsen_smt/inference.py:551-592` (SI),
  `:861-893` (SER)
- Cp bridge: `/Users/jess/src/jepsen-experiemnt/.claude/worktrees/agent-a40be9d7d3f63b300/scripts/elle_bridge/src/elle_bridge/classify.clj`
  (translator at lines 127-166)
- Probe scripts (not committed; in `/tmp/`):
  `probe_models.py` (enumerate satisfying SER orders),
  `probe_assignment_a.py` (force A; verify cyclic),
  `probe_4tx.py` (4-tx wrinkle escape),
  `wrinkle_test.py`/`wrinkle_test2.py`/`wrinkle_test3.py` (wrinkle isolation),
  `h11_eq_predicate.py` (eq variant of the demo),
  `h11_vs_cp.py` (head-to-head vs cp on eq variant),
  `h11_vs_cp_lt.py` (cp returns unsupported on lt variant),
  `wrinkle_vs_cp.py` (cp catches the cycle E13 misses),
  `wrinkle_e13_eq.py` (E13 says SAT on the case cp rejects),
  `reduce_test.py` (2-tx reduction),
  `label_invariance.py` (key-label permutation)

## End-state

`git status`: clean. No commits to the experimenter's branch. Uberjar
built at `scripts/elle_bridge/target/elle-bridge.jar` is a build
artifact; `target/` is in `.gitignore`, so it doesn't appear in git
status.
