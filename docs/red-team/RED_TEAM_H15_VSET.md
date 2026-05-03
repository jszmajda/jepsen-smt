# Red-team review of H15 VSet algebra

Reviewer: hostile context-free.
Target commit: `ebcafac`.
Worktree: `/Users/jess/src/jepsen-experiemnt/.claude/worktrees/agent-a8fa0dbf73c24bcd8`.

## Methodology

1. Reproduced the experimenter's six demos verbatim — all six pass as advertised
   (Z3 dominates; total ~50 ms wall).
2. Backed up `src/jepsen_smt/vset.py` (md5 `eb36aedc…`); restored at end (`md5` matches
   end-of-session).
3. Hand-built ~21 adversarial cases targeting the headline claims (no enumeration,
   strict-superset of Elle's closed-predicate, no encoding overhead, sound forced-value
   probe, demos pass for the right reasons).
4. Ran two surgical mutations of `vset.py` in-process to confirm the demos are
   load-bearing rather than self-fulfilling.
5. Cross-validated VSet narrowing verdicts against `inference.check_si` on three
   small histories.
6. Stress-tested AST composition (1, 10, 100, 500, 1000, 2500 predicates) and
   measured Z3 emptiness wall time.

All scratch test code lives in `/tmp/red_team_h15_*.py`; mutations were applied
in-memory (`VSet.intersect = …`), `vset.py` on disk was never edited.

## Mutations attempted

### Mutation 1: intersect emits PredOr instead of PredAnd
- **What I changed:** `VSet.intersect` returns `VSet(PredOr(self.pred, other.pred), …)`.
- **Hypothesis if claim is real:** demos 1, 4, 5 must break — emptiness of
  `(gt v 100) ∧ (lt v 50)` flips to non-empty under OR.
- **What actually happened:** Demo 5's empty-check returns `False` (was `True`).
  Mutation caught.
- **Verdict:** SUPPORTS_CLAIM (intersect is load-bearing for the demos).

### Mutation 2: forced_value drops the distinct-value probe (returns first model)
- **What I changed:** `Narrowing.forced_value` returns `m.eval(v_expr).as_long()`
  with no second SAT call.
- **Hypothesis if claim is real:** demo 2 must break — `forced_value(2)` should be
  `None` for unobserved key 2 (any `v ≤ 0` admissible) but the broken version
  returns whatever Z3's first model picked.
- **What actually happened:** `forced_value(2) = 0` (was `None`). Mutation caught.
- **Verdict:** SUPPORTS_CLAIM (the two-call probe is load-bearing).

## Adversarial cases

### A1 — Forced-value probe is genuinely unsound (FALSE POSITIVE)
- Construction:
  ```
  P = ¬(in_set v {500, 5000})       # so V-set absence pins v ∈ {500, 5000}
  A = make_vset(P, snap, key_universe=(0,)).complement()
  n = A.narrow([], complete=True)   # absence forces value(0) ∈ {500, 5000}
  ```
- Real answer: NOT forced (two values admissible).
- `forced_value(0, search_lo=-1000, search_hi=1000)` returns **500**.
- Why: Z3 picks `v=500` for the first model. The probe asks `∃ v ≠ 500 ∧ v ∈ [-1000, 1000] ∧ predicate-holds`.
  Predicate restricts v to `{500, 5000}`; in `[-1000, 1000]` only 500 qualifies. Probe UNSAT, function returns 500.
- **This is a soundness bug.** The probe's `search_lo / search_hi` arguments silently
  truncate the alt search; the function returns "uniquely forced to 500" when the
  truth is "either 500 or 5000."
- **Verdict:** WEAKENS_CLAIM #5 (forced-value extraction soundness). Documented caveat 3
  ("doesn't scale to unbounded value reasoning") understates this — it's not just
  a scalability gap, it's a *correctness* gap whenever an alternative satisfying
  value lies outside the default ±1000 search window. The signature does not warn the
  caller; nothing in the API shape suggests "soundness depends on tightly bounding
  the search range to the predicate's value range."

### A2 — `initial_zero=True` is dead code in `narrow` and `universal_emptiness_check`
- `Snapshot.initial_constraint_for(k)` is defined and returns `value_at(k) == 0`
  when `initial_zero=True`, but the string `initial_constraint_for` appears
  nowhere outside that method body. Both `VSet.narrow` and `VSet.universal_emptiness_check`
  ignore it.
- Reproduction: `Snapshot(name='x', initial_zero=True)`, `P = (gt v 0)`,
  `A.universal_emptiness_check()` → `False`. Expected `True` if the snapshot's
  initial-zero hint were honored (no key has `value > 0` if all are forced to 0).
- **Verdict:** WEAKENS_CLAIM #6 (demos pass for the right reasons). The snapshot's
  documented capability isn't wired in; setting it gives no observable effect.
  Caveat 5 ("VSet runs parallel solver") doesn't cover this — the inert flag is
  *inside* the prototype, not at the integration boundary.

### A3 — `complete=True` silently downgrades to partial when `key_universe=None`
- Code:
  ```python
  if self.key_universe is not None:
      for kk in self.key_universe: ...
  else:
      pass   # the open-K branch literally falls through
  ```
- Caller asks `complete=True` and gets back `Narrowing.complete = False`. No
  warning, no exception. The only signal is to read `Narrowing.complete` after
  the fact.
- Concrete consequence: with `key_universe=None`, `P=eq v 7`, observe `[(0, 7)]`,
  `complete=True`: `admits(1, 7)` returns `True`. Algebraically the absence side
  should rule that out (key 1 unobserved by a complete read of `eq v 7` ⇒ `value(1) ≠ 7`),
  but the open-K branch silently weakens, so an unsound "yes" is returned.
- **Verdict:** WEAKENS_CLAIM #2 (strictly more expressive than Elle on open-V).
  For open-V, narrowing's *absence* side is mute; the algebra reduces to
  "presence-only" — strictly *less* expressive than what the writeup claims for the
  open-K subcase. The H15_VSET_DEMO acknowledges this in caveat 1 but the code
  doesn't surface it at the call site.

### A4 — `cross_snapshot_intersect` is referenced in error message but never implemented
- `intersect()` raises `ValueError("…Use cross_snapshot_intersect to model two reads…")`.
- `grep` shows no implementation of `cross_snapshot_intersect` anywhere.
- **Verdict:** SUPPORTS the experimenter's caveat 4 (no cross-snapshot intersection),
  but the error message advertises an API that doesn't exist. Cosmetic but misleading.

### A5 — Cross-validation against `inference.check_si`
- Built three histories:
  1. `legit_read`: tx0 writes (1, 7); tx1 predicate-reads `gt v 0` and gets `[(1, 7)]`. SI=valid.
  2. `phantom_read`: same skeleton, tx1 gets `[]`. **SI=valid** (tx1 may have started before tx0 committed — under SI it can legitimately miss the row).
  3. `initial_empty`: tx0 alone reads `gt v 0` on initial state; gets `[]`. SI=valid.
- VSet's analogue treats `obs.final_state` as the snapshot's forced bindings.
- Verdicts:
  - case 1: `check_si=True`, VSet `consistent=True` — agree.
  - case 2: `check_si=True`, VSet `consistent=False` — **disagree**.
  - case 3: `check_si=True`, VSet `consistent=True` — agree.
- The disagreement on case 2 is a **framing gap**, not a bug per se: VSet's
  `narrow(complete=True)` asserts the snapshot already has `value(1)=7` and the
  predicate read returned `[]`, which is contradictory. But under SI a tx may
  legitimately have a different snapshot (start-before-commit). VSet, as built,
  has no notion of *which snapshot* the predicate read sees relative to the writer.
- **Verdict:** WEAKENS_CLAIM #2 (operational tractability on real workloads).
  The algebra answers a *different question* than `check_si`: VSet asks "is this
  observation consistent with this fixed snapshot?" while `check_si` asks "is
  there ANY snapshot assignment under SI's start_ts/commit_ts ordering?". For
  H15 to be operationally useful on real workloads it must integrate with E13's
  start_ts/commit_ts encoding, not run its own snapshot. The experimenter's
  caveat 5 acknowledges this; the disagreement on case 2 quantifies the gap.

### A6 — Composition stress: AST is recursive, not flat
- Chain `N` `intersect` calls; the AST is a left-leaning tree of depth `N`.
- `N=500`: AST compose 0.4 ms, Z3 emptiness 18 ms.
- `N=1000`: Python `RecursionError` in the AST evaluator (`py_eval` / `z3_eval` /
  `_pp` recurse over the AST without TCO).
- The "O(1) at the AST level" claim is true for a single `intersect` call (one
  `PredAnd` allocation) but false for a chain — the chain's *evaluation* is O(N)
  and crashes on default Python recursion limit.
- **Verdict:** WEAKENS_CLAIM #1 ("AST composes O(1)"). The wording in the writeup is
  defensible per-call but misleading about a 1000-pred chain. Real workloads in
  E13's corpus do compose tens of predicates per tx; 1000 isn't real. But the
  writeup's "Composed 5 VSets via .intersect chain in 0.011 ms" is a per-step
  microbenchmark, not amortized cost.

### A7 — Encoding-overhead claim: AST scales linearly, Z3 too
- Measured AST compose vs. Z3 emptiness across `N ∈ {1, 5, 10, 50, 100, 200, 500}`.
- Both grow linearly. AST is ~50× faster than Z3 emptiness in absolute terms.
- "No encoding-cost overhead vs. E13's existing encoder" was not directly testable
  (VSet runs a parallel solver — caveat 5), but the *shape* of the per-key absence
  clauses is identical to E13's, modulo the AST wrapper. So the claim
  *plausibly* holds when both are pointed at the same problem.
- **Verdict:** INCONCLUSIVE. The experimenter's own caveat 5 prevents a direct
  comparison; the integration step is the missing experiment.

### A8 — Aphyr's `WHERE v % 2 = 0` requires explicit enumeration
- Predicate vocabulary: `eq, neq, gt, lt, range, in_set, all`. No `mod`.
- The only way to express "even values" is `in_set v (… 200 elements …)` with an
  explicit enumeration of evens in some bounded range.
- A 200-element `in_set` narrows in ~0.5 ms; a 100k-element `in_set` narrows in
  **2 124 ms** — the predicate vocabulary forces enumeration, contradicting the
  "no enumeration" framing for arbitrary algebraic predicates.
- **Verdict:** WEAKENS_CLAIM #1 ("no enumeration" / strictly more expressive than
  Elle). For predicates outside the leaf vocabulary, the algebra ENUMERATES, which
  is exactly what Elle's closed-predicate does. The expressive-superset claim
  holds only for predicates the leaf vocabulary natively encodes (essentially
  range and equality on integers); for modular arithmetic, string LIKE, JSON
  containment, or any non-linear-integer predicate, the algebra falls back to
  in_set enumeration with no improvement over Elle.

### A9 — `universal_emptiness_check` with `key_universe=None` answers a weaker question
- When `key_universe is None`, the emptiness check skips both the per-key
  disjunction and the value-at-k tying clause (lines 303–308). So it just asks
  "is `predicate(k, v)` SAT for some free `(k, v)`?" with no link to the
  snapshot's actual values.
- For `(gt v 100) ∧ (lt v 50)` it correctly returns "empty" (the formula is UNSAT
  intrinsically). But for `(eq v 5)` with `key_universe=None`, it returns "not empty" —
  this answer is true of the *predicate*, not of the *VSet* (the VSet may genuinely
  be empty if no snapshot value equals 5 anywhere).
- **Verdict:** WEAKENS_CLAIM #4 (symbolic emptiness). The check answers
  "predicate satisfiable" in the open-K case, not "VSet empty in the snapshot."
  Documented partially in `H15_VSET_DEMO.md` ("symbolic emptiness in <1ms"), but
  the demo only tests the universally-empty case (`gt v 100 ∧ lt v 50` is UNSAT
  on its own), masking the missing snapshot tie.

### A10 — De Morgan, double negation
- `¬¬P` and `¬(P1 ∧ P2)` ≡ `¬P1 ∨ ¬P2` were tested operationally over six
  test values and several observation patterns. All agree.
- **Verdict:** SUPPORTS_CLAIM #1 (predicate algebra is logically sound at the
  AST/Z3 level). Boolean identities hold modulo what the AST reduces to in Z3.

### A11 — `narrow` with predicate-on-key (P = eq k 5)
- The vocabulary supports `field='k'`, but the experimenter's six demos only test
  `field='v'`.
- With `P = eq k 5`, universe `{0, 5, 7}`, obs `[(5, 100)]`, `complete=True`:
  - `forced_value(5) = 100`
  - `forced_value(0) = None`, `forced_value(7) = None` — value at non-matching keys is
    unconstrained.
  - `admits(0, 999) = True` — correct; predicate excludes key 0 from VSet, so
    value(0) is whatever.
- **Verdict:** SUPPORTS_CLAIM (but key-level predicates are untested in demos).
  The behavior is correct; coverage is thin.

### A12 — Double-narrow with contradictory observation
- `P = gt v 5`, observe `[(0, 3)]`, `complete=True`. 3 fails the predicate.
- `is_consistent() = False`. Correct.
- **Verdict:** SUPPORTS_CLAIM.

## Bottom line

H15 is **PARTIALLY SUPPORTED** — same verdict as the experimenter, with the
hostile-reviewer adjustments below. The algebra works as advertised for the
in-vocabulary predicates over finite-K / open-V cases the experimenter chose,
demonstrably enough that two adversarial mutations were caught. The failures
collected here are concentrated in three specific places:

1. **`forced_value` is unsound** — A1 shows a constructive false positive
   (returns `500` when the true answer is `{500, 5000}`). This is the most
   serious finding. Caveat 3 calls it "two-call SAT probing; doesn't scale";
   the truth is harsher: it's *unsound* whenever any genuine alternative lies
   outside the default `[-1000, 1000]` window. Default arguments encode a
   correctness assumption the API doesn't communicate.

2. **`Snapshot.initial_zero` is dead code** — A2 shows that toggling the flag
   has no observable effect on `narrow` or `universal_emptiness_check`. The
   demos never exercise it. The capability advertised in the dataclass docstring
   is not wired in.

3. **`complete=True` on open-K silently degrades** — A3 shows the absence side
   of narrowing falls through without a warning. The `Narrowing.complete` flag
   on the result is the only signal; the API reports success on a request it
   has not satisfied. This is documented in the writeup but not in the code.

The "no enumeration" framing of claim 1 holds at the AST level for one operation
(true) but is misleading for chains (A6, A7) and for predicates outside the leaf
vocabulary (A8 — the `v % 2 = 0` case forces in_set enumeration). The
strictly-more-expressive-than-Elle claim (claim 2) holds in the narrow case
of `gt`/`lt`/`range`/`eq` over `Z` (the open-V case the demo highlights), and
fails for arbitrary algebraic predicates.

The strongest *positive* result of the prototype is Demo 4's *consistent case* —
two predicate reads in a shared snapshot pin the third value through *predicate-induced
absence*, not direct observation. That is genuine reasoning closed-predicate
enumeration cannot do over open `V`. Mutation 2 confirmed this is the load-bearing
demo (forced_value's two-call probe is what makes Demo 4 print `forced_value(1)=5`
rather than some arbitrary first-model value).

Cross-validation against `check_si` (A5) revealed a framing gap, not a bug:
VSet narrows a *fixed* snapshot, while `check_si` searches over snapshot
assignments. To make H15 operationally tractable on real Jepsen workloads, the
algebra must be wired into E13's snapshot encoding — caveat 5 names this; A5
quantifies how far apart the two systems currently sit.

## Recommended honest restatement

Original (claim 1):
> The algebra composes O(1) at the AST level… Operations: VSet intersection,
> projection, complement, narrowing under additional observations.

Replace with:
> Each individual VSet operation (intersect, union, complement, project) is O(1)
> Python work: a single AST node allocation. Composing N operations yields an
> AST of depth N which Z3 evaluates in time linear in N (≈4 ms per 100 nested
> intersects, recursion-depth limit at ~1000). For predicates within the leaf
> vocabulary (eq/neq/gt/lt/range/in_set), no enumeration of the value universe
> occurs at the algebra level. For predicates outside that vocabulary
> (modular arithmetic, string operators, custom functions) the only encoding
> available is in_set enumeration with the same scaling behavior as Elle's
> closed-predicate.

Original (claim 2 reframed):
> Strictly more expressive than Elle's closed-predicate language for open-V
> predicates… at no encoding-cost overhead vs. E13's existing encoder.

Replace with:
> For the *finite-K, open-V* subcase with predicates in the leaf vocabulary
> (gt/lt/range/eq over Z), the algebra answers narrowing and forced-value
> queries that Elle's closed-predicate cannot — Demo 2 and Demo 4's consistent
> case are concrete witnesses. Outside that subcase (open-K, non-vocabulary
> predicates) the algebra silently degrades: open-K loses the absence side of
> narrowing without warning, and non-vocabulary predicates require explicit
> in_set enumeration. The encoding-cost-overhead-vs-E13 claim is currently
> untestable: VSet runs a parallel solver (caveat 5); the integration is future
> work.

Original (claim 5, implicit):
> forced_value extraction is sound.

Replace with:
> forced_value(k, search_lo=-1000, search_hi=1000) returns "uniquely forced to v"
> only when v is forced *within the search range*. If genuine alternatives lie
> outside the range, the function returns a false positive. The default
> (-1000, 1000) is sound only when the snapshot's value range is bounded by it;
> for `eq v 5000` or any predicate whose admissible values stretch past the
> default, the caller MUST set search_lo / search_hi appropriately. The API does
> not warn on default-range mismatch.

## Specific code changes that would address findings

1. **A1 (forced_value soundness):** make `search_lo` / `search_hi` either
   mandatory, or auto-derive them from the predicate's literal bounds, or default
   to `Optional` and use Z3 quantifier elimination (`z3.simplify(z3.ForAll([v_alt], …))`)
   when no bounds given. At minimum, raise on the (range, predicate) pair if any
   admissible value provably lies outside the range — the existing predicate AST
   has enough structure to enumerate `eq` / `in_set` literals.

2. **A2 (dead `initial_zero`):** in `VSet.narrow`, before adding per-key absence,
   call `s.add(self.snapshot.initial_constraint_for(kk))` for each `kk` in the
   universe. In `universal_emptiness_check`, do the same. Or remove
   `initial_constraint_for` from `Snapshot` and remove the `initial_zero` flag
   if it's not yet meant to be live.

3. **A3 (silent open-K degrade):** when `complete=True` and `key_universe is None`,
   either (a) raise `ValueError("complete=True requires a finite key_universe")`,
   or (b) emit a `warnings.warn(…)` with the partial-narrowing diagnostic.
   Currently the only signal is the `Narrowing.complete` field on the return
   value, and the `narrow` docstring says nothing about this branch.

4. **A4 (cross_snapshot_intersect):** delete the reference from the error message
   until the helper exists. Or stub it out and `raise NotImplementedError("see H15
   caveat 4")`.

5. **A5 (parallel-solver framing gap):** integrate `VSet.narrow` so it reuses
   E13's `SIEncoding.solver` and snapshot variables instead of constructing a
   fresh `Snapshot` per VSet. Then a property test on the boundary corpus can
   assert `vset.narrow(...).is_consistent() == check_si(obs).ok` modulo the
   per-tx scoping. This is caveat 5 + caveat 6 combined and is the natural next
   experiment.

6. **A6 (recursion limit):** convert `py_eval` / `z3_eval` / `_pp` to iterative
   AST walks, or build the Z3 expression with a `z3.And(*list)` of leaf clauses
   instead of nested `z3.And(left, right)`. The AST level is fine; the recursion
   issue is in the lowering.

7. **A8 (predicate vocabulary):** add `mod`, `like`, and a generic `lambda`
   escape hatch (Z3 lambda or a user-supplied `(k_expr, v_expr) -> BoolRef`
   callable) so users can express predicates that aren't `in_set`-enumerable.
   Document that `lambda` predicates may not be SAT-decidable.

8. **A9 (open-K emptiness):** in `universal_emptiness_check`, when
   `key_universe is None`, either return `INDETERMINATE` (a third state) or
   answer "is the predicate satisfiable" with that semantics in the docstring,
   or use Z3 `ForAll` over a fresh `(k, v)` to get a stronger statement. As
   written, the open-K answer silently weakens and the demo masks it.

9. **Test surface:** add property tests on the boundary corpus — for every
   history that `check_si` accepts, the VSet analogue should be SAT (modulo
   the snapshot framing fix in 5); for every history `check_si` rejects, VSet
   should be UNSAT for *some* snapshot interpretation. Without that, the demos
   are six anecdotes; the property test would make the partial-support claim
   defensible across distribution.

— end —
