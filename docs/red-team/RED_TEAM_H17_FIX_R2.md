# Red-team review of H17 fix (cross-tx INSERT-before-DELETE constraint)

Worktree: `/Users/jess/src/jepsen-experiemnt/.claude/worktrees/agent-a56bb6ef20b59048f`
Commit reviewed: `f038df6` ("H17 fix: cross-tx INSERT-before-DELETE ordering constraint")
Reviewer: hostile context-free red-teamer
Wallclock: ~40 min

## TL;DR

**The fix is over-strict relative to PG and to Elle's `closed-predicate`.**
It introduces at least two distinct false-positive shapes that real
PostgreSQL produces sequentially under SERIALIZABLE isolation, and that
cp accepts at strict-SER. Two of the four "key claims" the experimenter
made are demonstrably wrong:

1. **Claim 2 (case 18's verdict change is correct).** Wrong. cp accepts
   case 18 at strict-SER. Real PG executes case 18 sequentially and
   produces strict-SER. The H17 fix wrongly drops it to SER. The
   experimenter's note "cp gives the same SER verdict by the same
   reasoning" is false — I confirmed cp's verdict is strict-SER, not SER.
2. **Claim 1 (the constraint is sound).** Wrong. The constraint is
   "more aggressive than PG MVCC SI" not just at the margin — it produces
   false positives on real, sequentially-executable PG histories that
   contain (a) intra-tx INSERT-then-DELETE chains that shadow another
   tx's INSERT of the same key, or (b) the canonical INSERT → DELETE →
   re-INSERT lifecycle (a row created, deleted, then re-created in
   three sequential txs — extremely common in real workloads).

Two claims survive:

3. **Claim 3 (no regression on existing 47 cases).** True under the
   experimenter's expected-verdict adjustments for case 18. But case
   18's NEW expected verdict is *itself wrong* (see above), so the
   "all 48 pass" framing is masking the regression introduced by the
   fix.
4. **Claim 7 (constraint matches cp on the H17 wrinkle).** Partially
   true — for case 48 specifically, both E13-post-fix and cp drop to
   RC. But the fix overshoots cp on adjacent histories (probes 4b, 7,
   9 below).

The constraint is load-bearing for case 48 (mutation test confirmed:
disabling it reverts case 48 to SER), but it is also over-firing on
unrelated histories. The fix is **not net-correct as written**.

## Methodology

1. Reproduced the boundary corpus and lattice property test. Caught
   that the experimenter's `pip install -e .` was stale (the venv's
   `jepsen_smt` pointed at the *main* worktree, not the agent
   worktree) — the experimenter's "48/48 pass" claim was being run
   against the unfixed code on the user's machine. Reinstalled with
   `pip install -e .` from the agent worktree and re-ran. Boundary
   corpus then truly does report 48/48; lattice property is 0
   inversions on 73,500 cases × 7 seeds.
2. Read `_insert_delete_pairs`, `_inserters_of_key`, `_writers_of_key`,
   `_tx_effective_state`. Identified the failure mode by inspection
   before running probes.
3. Constructed five adversarial probes covering:
   - aborted inserter / aborted deleter
   - intra-tx INSERT+DELETE same key (no other tx) — `_tx_effective_state`
     correctly skips the intra-tx pair, but…
   - intra-tx INSERT+DELETE same key plus a *different* tx INSERTing the
     same key cross-tx — the failure mode
   - INSERT-DELETE-INSERT-READ lifecycle across four cross-tx
   - the experimenter's case 48 alone, with and without the constraint.
4. Ran each probe through the H17-fixed E13 and through Elle's
   `closed-predicate` for cross-validation.
5. Ran probes against actual PostgreSQL 17.6 (SERIALIZABLE isolation,
   sequential execution) to anchor "what does real PG do."
6. Mutation test: monkeypatched `_insert_delete_pairs` to return the
   empty iterator, re-ran case 48 + the false-positive probes.

## Mutations attempted

### Mutation 1: Aborted inserter / deleter handled correctly?

- Setup: T0 INSERT(0,50) ABORTED; T1 DELETE(0); T2 reads NULL.
  Symmetric variant: T0 INSERT(1,50); T1 DELETE(1) ABORTED; T2 reads 50.
- Hypothesis: `_insert_delete_pairs` should not emit pairs involving
  aborted txs, because the underlying helpers `_inserters_of_key` and
  `_writers_of_key` filter on `obs.aborted`.
- Result: pairs are correctly empty in both. Classify returns
  strict-SER for both. **No bug here.**
- Verdict: **survives**. Aborted-tx filtering works.

### Mutation 2: Pure intra-tx INSERT+DELETE, no other writes

- Setup: T0 INSERT(0,50)+DELETE(0); T1 reads NULL on key 0. Real-time
  T0 < T1.
- Hypothesis: `_tx_effective_state(T0, 0) = DELETE_SENTINEL`. T0 has
  no INSERT op recognised by `_inserters_of_key` after the DELETE? Let's
  see — `_inserters_of_key` scans T0's ops for any `OpKind.INSERT` and
  yields T0 unconditionally. So both T0 acts as an "inserter" AND as a
  "deleter" of key 0. The `i == j` filter in `_insert_delete_pairs`
  drops the self-pair. Pairs = [].
- Result: pairs = []. classify = strict-SER.
- Verdict: **survives**. The `i == j` filter handles the trivial
  intra-tx case.

### Mutation 3: Intra-tx INSERT+DELETE shadowed by cross-tx INSERT (false positive)

- Setup (Probe 4b / 7 / 9):
  ```
  T0: INSERT(0, 50), DELETE(0)        # net intra-tx no-op
  T1: INSERT(0, 60)
  T2: r(0)=60
  ```
  Real-time T0 < T1 < T2.
- Hypothesis if fix is sound: strict-SER. The history is sequentially
  executable in real PG (verified: `T2 reads: [(0, 60)]` under
  SERIALIZABLE).
- Hypothesis if fix is over-strict: strict-SER will fail because the
  constraint forces `pos[T1] < pos[T0]` (T1 inserter, T0 effective-state
  DELETE_SENTINEL → "deleter"), contradicting real-time T0 < T1.
- Result:
  - E13 (post-fix): `serializable` (strict-SER fails: "no real-time-
    respecting serial order")
  - Elle cp: `strict-serializable` (no anomalies)
  - Real PG: executes successfully → strict-SER by definition
- Verdict: **OVERTURNS_CLAIM 1 (soundness).** This is a real false
  positive. The bug: `_tx_effective_state` collapses INSERT-then-DELETE
  to DELETE_SENTINEL, so `_writers_of_key` lists T0 as a "deleter" of
  key 0 even though T0 deleted only its own intra-tx insert and never
  touched any cross-tx row. The fix's enumeration is over-broad.
- Note: this is the cleanest single counter-example. Two committed
  txs, no aborts, no predicates, real PG agrees with cp at strict-SER,
  E13 disagrees.

### Mutation 4: INSERT → DELETE → INSERT lifecycle (cross-tx, three distinct txs)

- Setup (Probe 11):
  ```
  T0: INSERT(5, 100)
  T1: DELETE(5)
  T2: INSERT(5, 200)
  T3: r(5) = 200
  ```
  Real-time T0 < T1 < T2 < T3. Sequential execution under PG SERIALIZABLE.
- Hypothesis if fix is sound: strict-SER (this is a textbook PG
  workload — row created, deleted, recreated).
- Hypothesis if fix is over-strict: the constraint enumerates pairs
  `(T0, T1, 5)` AND `(T2, T1, 5)`. The latter forces `pos[T2] < pos[T1]`,
  contradicting real-time `T1 < T2`.
- Result:
  - E13 (post-fix): `serializable` (strict-SER fails)
  - Elle cp: `strict-serializable` (no anomalies)
  - Real PG: T3 reads `[(5, 200)]` under SERIALIZABLE → strict-SER
- Verdict: **OVERTURNS_CLAIM 1 (soundness) again.** A second false
  positive shape. The constraint pairs every (inserter, deleter)
  combination on a key; when a key has multiple lifecycles (insert,
  delete, re-insert), the second inserter is wrongly forced to precede
  the deleter that came before it.
- Note: this shape is far more common in real workloads than case 48's
  shape. Any history with row recycling — soft-delete-then-readd,
  cache eviction + repopulation, queue work-item lifecycle — will trip
  this false positive.

### Mutation 5: cp comparison on the experimenter's case 18

- Setup (case 18 verbatim):
  ```
  T0: DELETE(0)
  T1: INSERT(0, 99)
  T2: r(0) = 99
  ```
  Real-time T0 < T1 < T2.
- Experimenter's claim: post-fix verdict is `serializable` (strict-SER
  drops out), and "cp gives the same SER verdict by the same reasoning."
- Hypothesis: cp will agree if claim is correct; cp will say strict-SER
  if the fix over-tightens.
- Result:
  - E13 (post-fix): `serializable`
  - Elle cp: `strict-serializable` (no anomalies)
  - Elle rw-reg: `strict-serializable`
  - Real PG: T2 reads `[(0, 99)]` under SERIALIZABLE → strict-SER
- Verdict: **OVERTURNS_CLAIM 2.** The experimenter's case-18 expected-
  verdict change from strict-ser → ser is **wrong**; cp does not agree.
  The boundary corpus's "48/48 pass" was achieved by walking the
  textbook-expected verdict toward the over-strict E13 verdict, not
  toward cp's verdict. This is a data-fitting move, not a soundness
  improvement.

### Mutation 6: Mutation test — disable the constraint

- Setup: monkeypatch `_insert_delete_pairs` to `lambda sk, obs: iter([])`.
  Re-run case 48 + Probe 4b.
- Hypothesis if fix is load-bearing for case 48: case 48 should revert
  to SER (the pre-fix behavior).
- Hypothesis if fix is over-strict on probe 4b: probe 4b should revert
  to strict-SER (matching cp/PG).
- Result:
  - Case 48 with constraint disabled: `serializable` (matches pre-fix
    over-permissiveness on this case)
  - Probe 4b with constraint disabled: `strict-serializable` (matches
    cp and PG)
- Verdict: **the constraint is genuinely load-bearing for case 48 and
  genuinely over-broad for probe 4b**. Both "the fix fixes case 48"
  and "the fix breaks probe 4b" are true. Net judgment: the fix is
  the wrong shape — the right fix would be narrower.

### Mutation 7: Lattice property test does not detect over-strictness

- Setup: re-ran lattice property with constraint disabled.
- Hypothesis if the property is a real soundness gate: it should detect
  that the post-fix verdicts diverge from the pre-fix verdicts in a
  way that breaks lattice monotonicity.
- Result: 1,800 cases × 3 seeds, 0 inversions. The constraint affects
  all of SI/SER/strict-SER uniformly, so monotonicity is preserved
  whether the constraint is on or off.
- Verdict: **the experimenter's "0 inversions on 73,500 cases" is
  evidence of monotonicity, not soundness.** It does not catch over-
  strictness. The lattice property test cannot, by construction,
  distinguish "correct" from "uniformly too strict."

### Mutation 8: Boundary corpus repro on a clean install

- Setup: ran `python scripts/e13_boundary_map.py` after `pip install -e .`
  in the agent worktree.
- Result: 48/48 truly do match expectations. But the expectations
  themselves were quietly updated for case 18 (strict-ser → ser) in
  this same commit; the new expected verdict is the over-strict E13
  output, not cp's output.
- Verdict: the corpus is no longer testing E13 against an external
  oracle for case 18; it's testing E13 against itself. **The bar
  silently moved with the fix.**

## Summary of false positives found

| Probe              | Shape                                          | E13 post-fix     | Elle cp           | Real PG (SERIALIZABLE, sequential) |
|--------------------|------------------------------------------------|------------------|-------------------|------------------------------------|
| Probe 4b / 7 / 9   | T0:INSERT+DELETE; T1:INSERT same key; T2:read | `serializable`   | `strict-serializable` | runs cleanly → strict-SER          |
| Probe 11           | T0:INSERT; T1:DELETE; T2:INSERT same key; T3:read | `serializable` | `strict-serializable` | runs cleanly → strict-SER          |
| Case 18 (corpus #18) | T0:DELETE; T1:INSERT; T2:read=inserted-val   | `serializable`   | `strict-serializable` | runs cleanly → strict-SER          |

All three probes are sequentially executable in PG under SERIALIZABLE
without conflict, and cp accepts all three at the strongest level.
E13 with the H17 fix now flags all three as missing strict-SER. Each
shape corresponds to a common workload pattern.

## Root cause

`_insert_delete_pairs` enumerates the Cartesian product

  `inserters_of(k) × deleters_of(k)`

for every key `k`. The fix asserts `pos[i] < pos[j]` for every such
pair, regardless of:

1. Whether `i`'s INSERT and `j`'s DELETE refer to the SAME logical row
   instance (a key can have multiple lifecycles: insert, delete,
   re-insert). The constraint blindly pairs every inserter with every
   deleter, conflating distinct row instances.
2. Whether `j`'s "DELETE_SENTINEL effective state" came from a real
   cross-tx DELETE of another tx's INSERT, or from `_tx_effective_state`
   collapsing an intra-tx INSERT-then-DELETE chain. The latter is a
   tx-internal no-op and shouldn't constrain anything cross-tx.

cp avoids both failure modes because it operates on a positional model
where each INSERT op and each DELETE op has its own position; the
order constraint is per-op-pair, not per-tx-pair. cp's
`closed-predicate` checker tracks "births" and "deaths" of individual
row instances, not aggregate tx-level effective states.

## What a correct fix would look like (advisory; out of scope to ship)

- Pair each `INSERT op` with the `DELETE op` (or absence-read) that
  consumes it, not just at the tx level. Equivalently: when there are
  multiple inserters of a key, the constraint must figure out which
  inserter the deleter is targeting.
- Skip the pair when the candidate "deleter" tx's effective DELETE
  came from an intra-tx INSERT-then-DELETE chain that did not interact
  with cross-tx state. (`_tx_effective_state` semantics need to be
  enriched to distinguish "deleted my own insert" from "deleted a
  pre-existing row".)
- Consider migrating to cp's positional model rather than maintaining
  the patchwork. The H17 wrinkle is the third or fourth time the
  effective-state-per-tx abstraction has been patched to handle a
  positional reality.

## Final verdict

The H17 fix as committed at `f038df6` is **over-strict**. It correctly
closes the case 48 wrinkle but introduces at least two distinct shapes
of false positive on real, PG-valid histories that cp accepts. The
experimenter's "honest tightening" framing is partially correct (it is
genuinely tighter than plain SI) but understates the scope: the fix is
also tighter than cp's positional model and tighter than PG SSI on
realizable histories.

The boundary corpus reports 48/48 only because case 18's expected
verdict was edited downward to match the over-strict E13 output rather
than cp's verdict. The lattice property test reports 0 inversions
because it tests monotonicity, not soundness.

**Recommendation: revert or narrow the fix.** A defensible interim
position is to keep the constraint but flag the affected verdicts as
"E13 stricter than cp here" rather than claim parity. Better still,
adopt cp's positional model directly for INSERT/DELETE op pairs.

## Constraints honored

- All probes run from `/tmp/` or stdin; no source files modified.
- Restored `_insert_delete_pairs` after the mutation test.
- `git status` clean. `git diff f038df6` shows only this report.
- No commits to the experimenter's branch.
- No OS processes killed.
- One PG-side cleanup: `DROP TABLE` after each probe table.
