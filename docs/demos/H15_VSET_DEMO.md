# H15: Symbolic VSet algebra — prototype + demo

**Date:** 2026-04-27
**Hypothesis:** *Set-theoretic algebra over predicate version-sets is operationally tractable on real workloads.*
**Status:** PROVISIONAL — partial support, with the precise scope honestly bounded below.

## What was built

- `src/jepsen_smt/vset.py` — a symbolic `VSet` algebra:
  - `VSet(predicate, snapshot, key_universe)` — symbolic version set.
  - Predicate AST extends the project's tuple-shaped vocabulary (`eq`, `neq`, `gt`, `lt`, `range`, `in_set`, `all`) with `PredAnd`, `PredOr`, `PredNot`, `PredTrue`, `PredFalse` combinators.
  - `Snapshot` exposes `value_at(k)` returning a Z3 IntRef, with optional `forced` bindings for known values.
  - Operations: `intersect`, `union`, `complement`, `project`.
  - `narrow(observed_rows, complete=True)` — push an observation through a VSet; returns a `Narrowing` carrying the assembled Z3 solver state.
  - `Narrowing.is_consistent()`, `Narrowing.forced_value(k)`, `Narrowing.admits(k, v)`.
  - `VSet.universal_emptiness_check()` — symbolic emptiness via one Z3 SAT call.
- `scripts/h15_vset_demo.py` — six demonstrations (all pass).

## The algebra in one paragraph

A `VSet` carries a *predicate AST* (not an enumerated set), a *symbolic snapshot* (each key's visible value is a Z3 variable plus optional forced binding), and an optional finite *key universe*. Membership of `(k, v)` is the conjunction `predicate(k, v) ∧ snapshot.value_at(k) = v`, lowered to a Z3 `BoolRef`. Operations transform the AST: `intersect` builds a `PredAnd`, `union` a `PredOr`, `complement` a `PredNot`, `project` restricts the universe. None of these enumerate values; all are O(1) at the algebra level. `narrow` is the load-bearing operation: it pushes the rows of an observation as `value_at(k) = v` constraints into a Z3 solver, and (if the universe is finite and `complete=True`) emits per-key absence constraints `¬predicate(k, value_at(k))` for keys not in the observed result. Forced-value queries become two Z3 SAT calls (find a model; ask whether a different value is also admissible).

## Demonstrated cases

The demo runs in ~50ms total (Z3 dominated). Each banner-marked section in `scripts/h15_vset_demo.py` exercises one capability.

### Demo 1 — Intersection over a finite key universe
`P1 = gt v 50`, `P2 = lt v 100`. `A.intersect(B)` returns a `VSet` whose predicate is `(P1 ∧ P2)` AST. **No enumeration of integer values 51..99 occurs.** The membership constraint for a row `(k=2, v=75)` is the Z3 expression `And(And(75 > 50, 75 < 100), snap_v_2 == 75)` — Z3 simplifies this internally; we never iterate.

### Demo 2 — Narrowing over an OPEN value universe (the H15 motivator)
`P = gt v 0` over Z (unbounded values), keys `{0, 1, 2}`. Observation: `[(0, 7), (1, 42)]`. Naive enumeration would have to try every (k, v) ∈ Z² to check whether the absence side holds. The symbolic narrowing produces:
- `forced_value(0) = 7` ✓
- `forced_value(1) = 42` ✓
- `forced_value(2) = None` (admits any v ≤ 0; not pinned). `admits(k=2, v=-1)=True`, `admits(k=2, v=5)=False`, `admits(k=2, v=100)=False` — all correct.

This is the case where E13's bridge to Elle's `closed-predicate` returns `unsupported`. The VSet algebra returns a precise, queryable answer.

### Demo 3 — Complement
`P = in_set v {1,2,3}`, `¬P = "value not in {1,2,3}"`. Symbolic only — never materializes "all integers other than 1,2,3". `narrow(¬P, [(0, 5)])` is consistent; `narrow(¬P, [(0, 2)])` is UNSAT (since 2 ∈ {1,2,3}, so 2 ∉ ¬P).

### Demo 4 — Intersection narrowing forces the snapshot
Two predicate reads in the same snapshot, P1 = gt v 10, P2 = lt v 20.
- **Consistent case**: Obs(P1) = `[(0,15), (2,17)]`, Obs(P2) = `[(0,15), (1,5), (2,17)]`. The combined narrowing forces `value(0)=15, value(1)=5, value(2)=17` — even though `value(1)` is *not* observed by P1's read; it's deduced from "P1 absence on key 1 ⇒ value(1) ≤ 10" combined with "P2 presence (1, 5) ⇒ value(1) = 5".
- **Inconsistent case**: Same predicates, but P2 also omits key 1. P1's absence ⇒ value(1) ≤ 10. P2's absence ⇒ value(1) ≥ 20. UNSAT, correctly detected.

This is the **load-bearing demonstration**: the algebra closes a constraint chain through *two different predicates* over a shared snapshot, getting forced values that no single predicate could determine alone.

### Demo 5 — Symbolic emptiness
`(gt v 100) ∧ (lt v 50)` — no integer is both > 100 and < 50. Z3 discharges this in **0.5ms**, symbolically. `(gt v 100) ∧ (lt v 200)` is correctly reported non-empty (also 0.5ms).

### Demo 6 — Comparison against E13's existing predicate encoder
A 5-VSet intersection chain composes in **0.011ms** at the algebra level (just AST nodes); the final emptiness check takes **4.2ms** in Z3. A finite-K narrowing converges to a forced value in one query. See "honest assessment" below for what this shows vs. what it doesn't.

## Comparison with E13's existing predicate encoder

E13's `check_si` (and `check_ser`, `check_strict_ser`) emits per-key clauses inside the loop `for k in _full_key_universe(...)`. The predicate appears only as a *guard* on which case-arm of the loop fires (`if k in observed_by_key`, `if predicate_matches(...)`, etc.). The version set is never a first-class object; the relationship between two predicate reads in the same tx is implicit in Z3's underlying reasoning.

What VSet adds:
1. **Composability before encoding**. `A.intersect(B)`, `A.complement()`, `A.project(K)` all happen at the algebra level without re-encoding. E13 has to re-emit per-key clauses for every predicate read.
2. **A single API for narrowing**. `vset.narrow(rows)` returns a `Narrowing` whose forced-value queries are a clean external interface, not a property you have to read off the solver state inside a check function.
3. **Open-universe handling that's algorithmic, not language-restricted**. Elle's `closed-predicate` requires a finite, enumerable universe. `gt v 0` over Z falls outside its supported language. The VSet encoding pushes the predicate to Z3 as a constraint formula directly; Z3 reasons symbolically (no enumeration of integers).

What VSet does NOT add (honest):
1. **Z3 still does the heavy lifting.** For finite key universes, the per-key absence constraints we emit in `narrow` are *exactly* the same shape as E13's per-key absence clauses. The "no enumeration" claim is true at the *algebra level* (the AST has no values inlined) but Z3 may internally instantiate per-value reasoning when discharging. We are not solving the problem more efficiently in absolute terms — we are exposing a cleaner interface over the same solver.
2. **The "open universe" case still relies on Z3's int theory.** When `key_universe = None` and we don't enumerate keys, we simply omit the per-key absence clause — we don't replace it with a `ForAll` quantifier. The current implementation degrades to "presence-only" narrowing in the unbounded-key case. A `ForAll`-style absence quantifier could be added, but Z3's quantifier handling is brittle for arbitrary predicates.

## Honest assessment of H15

The hypothesis as stated:
> *Set-theoretic algebra over predicate version-sets is operationally tractable on real workloads. Operations: VSet intersection, projection, complement, narrowing under additional observations.*

**What is supported:**
- Intersection, projection, complement, and finite-universe narrowing all work as advertised.
- The algebra-level operations are O(1); only the eventual SAT/forced-value queries hit Z3.
- Demo 4 — the *consistent case* — gives forced values that no single predicate's evidence could determine alone. This is real reasoning that closed-predicate enumeration over an unbounded value space cannot do.
- Demo 5 — symbolic emptiness on `(gt v 100) ∧ (lt v 50)` — is the cleanest "set theory beats graphs" win in the demo. Z3 closes it in <1ms; closed-predicate, given an unbounded value type, would not even produce the question.

**What is weakened:**
- For finite key universes, the algebra is a refactor of what E13's encoder already does internally. The composability is a real ergonomic win (you can compose 5 predicates in microseconds without re-encoding) but the underlying SAT cost is unchanged.
- The "open universe" claim is partially symbolic: open in the *value* dimension (Z3's int theory handles `gt v 0` symbolically) but not yet open in the *key* dimension (we degrade to presence-only narrowing when `key_universe = None`).
- Forced-value queries currently use a two-call SAT-then-distinct probe rather than a true universal quantifier. This works for bounded-domain cases but doesn't scale to unbounded value ranges where uniqueness must be inferred from the predicate's structure.

**What's harder than expected:**
- The interaction between the snapshot's free variables and the predicate's quantifier-free formula is delicate. Z3's pre-built integer reasoning handles the simple cases; quantified absence (∀k ∉ observed. ¬P(k, value(k))) is hard to express without instantiating per-key.
- Naming snapshot variables consistently across multiple VSets is brittle. Currently solved by sharing a `Snapshot` object; in production this would need a registry tied to E13's existing tx-snapshot encoding.

**Verdict:** H15 is **partially supported**. The algebra is operationally tractable for the cases covered (finite K, open V; up to ~50 keys composes in microseconds; emptiness checks in milliseconds). The framing "set theory beats graphs" is supported in the narrow sense that the predicate composition layer is strictly more expressive than Elle's enumerative `closed-predicate` for open-V predicates — but the underlying solving work is the same as E13's existing encoder, not a separate algorithmic win. The hypothesis would benefit from being **reframed**: not "set theory beats graphs" tout court, but "a predicate-algebra interface over the SMT encoding gives strictly more expressive composition than Elle's predicate language, at no encoding-cost overhead."

## What's not yet built

- Cross-snapshot intersection (when two VSets are over different tx snapshots, e.g. SER analysis across a chain).
- Integration with E13's `check_si` so VSet narrowing actually drives the existing per-tx encoding rather than running a parallel solver.
- A property test that VSet-via-Z3 verdicts agree with E13's `check_si` verdicts on the boundary corpus.
- True unbounded-key narrowing via Z3 `ForAll` quantifiers (likely brittle without a finite-model-check escape hatch).

These are not blockers for the prototype. They are the natural next steps if the orchestrator decides to take H15 from PROVISIONAL to SUPPORTED.

## Files

- `src/jepsen_smt/vset.py` — algebra prototype.
- `scripts/h15_vset_demo.py` — six demos.
- `H15_VSET_DEMO.md` — this writeup.
