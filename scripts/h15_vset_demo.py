"""H15 demo: symbolic VSet algebra in action.

Walks four cases to demonstrate that VSet operations (intersect,
project, complement, narrow) work symbolically — without enumerating
the version set.

Usage:
    PYTHONPATH=src python scripts/h15_vset_demo.py
"""

from __future__ import annotations

import sys
import time

import z3

# Make the project module importable when run from repo root.
sys.path.insert(0, "src")

from jepsen_smt.vset import (
    VSet, Snapshot, make_vset, PredAnd, PredOr, PredNot, PredTrue, PredFalse,
    py_eval, z3_eval, _pp,
)


def banner(title: str) -> None:
    print()
    print("=" * 72)
    print(title)
    print("=" * 72)


def demo_1_intersection_finite() -> None:
    banner("Demo 1: Intersection over a finite key universe")
    """Two predicate reads in the same tx (same snapshot):
       P1 = (gt v 50)    "value > 50"
       P2 = (lt v 100)   "value < 100"
       Universe: keys 0..4. Snapshot is symbolic; values unknown a priori.

       Algebraic claim: VSet(P1) ∩ VSet(P2) = VSet(P1 ∧ P2)
                      = { (k, v) : 50 < v < 100 ∧ value(k) = v }.

       Symbolically, intersect just conjoins predicates — no
       enumeration of which 49 integers (51..99) satisfy P1 ∧ P2."""

    snap = Snapshot(name="t0", initial_zero=False)
    keys = (0, 1, 2, 3, 4)

    P1 = ("gt", "v", 50)
    P2 = ("lt", "v", 100)

    A = make_vset(P1, snap, keys)
    B = make_vset(P2, snap, keys)
    AB = A.intersect(B)

    print(f"  A:  {A}")
    print(f"  B:  {B}")
    print(f"  AB: {AB}")
    print()
    print(f"  Predicate AST of A ∩ B is: {_pp(AB.predicate)}")
    print(f"  No enumeration of values 51..99 occurred.")
    print()

    # Membership of a specific row: symbolic constraint, not boolean.
    print("  Membership constraint of (k=2, v=75) in A∩B (Z3 form):")
    print(f"    {AB.explicit_membership_constraint(2, 75)}")


def demo_2_open_universe_narrowing() -> None:
    banner("Demo 2: Narrowing over an open (infinite) value universe")
    """The classic case where naive enumeration is intractable:

       P = (gt v 0) over an unbounded integer value space.

       Hand-built observation: tx t0 reads `gt v 0` and gets back
       [(0, 7), (1, 42)]. Under SI's snapshot consistency, this
       observation forces:
          value(0) = 7,  value(1) = 42  AT t0's snapshot
          ∀k ∉ {0, 1}. value(k) ≤ 0 (otherwise it would have appeared)

       Naive enumeration would have to try every (k, v) pair in Z² to
       check membership. The symbolic encoding pushes the predicate as
       a Z3 formula and asks the solver to prove forced values + the
       residual universal absence quantifier.

       We demonstrate:
       (a) consistency under the observation
       (b) value(0) and value(1) become forced
       (c) value(2) is *not* forced positive — the absence side
           confines it to v ≤ 0 but doesn't pin a value."""

    snap = Snapshot(name="t0_open", initial_zero=False)
    keys = (0, 1, 2)  # finite K, infinite V

    P = ("gt", "v", 0)
    A = make_vset(P, snap, keys)

    print(f"  VSet: {A}")
    obs = [(0, 7), (1, 42)]
    print(f"  Observation: {obs}")
    print(f"  Implicit absence: key 2 NOT in result ⇒ value(2) ≤ 0")
    print()

    narrowing = A.narrow(obs, complete=True)
    consistent = narrowing.is_consistent()
    print(f"  Is consistent? {consistent}")
    print()

    f0 = narrowing.forced_value(0)
    f1 = narrowing.forced_value(1)
    f2 = narrowing.forced_value(2)
    print(f"  forced_value(0) = {f0}    (expected 7)")
    print(f"  forced_value(1) = {f1}    (expected 42)")
    print(f"  forced_value(2) = {f2}    (expected None — multiple v ≤ 0 admissible)")

    # Sanity: values that should be admissible at k=2.
    print()
    for v_try in (-1, 0, 5, 100):
        ok = narrowing.admits(2, v_try)
        comment = "OK" if (ok == (v_try <= 0)) else "MISMATCH"
        print(f"  admits(k=2, v={v_try}) = {ok}   {comment}")


def demo_3_complement() -> None:
    banner("Demo 3: Complement of a predicate VSet")
    """P = (in_set v {1, 2, 3}). Complement is ¬P = "value not in
    {1,2,3}". Symbolically just wraps in PredNot — no materialization
    of "all integers other than 1, 2, 3"."""

    snap = Snapshot(name="t0_comp", initial_zero=False)
    keys = (0, 1)

    P = ("in_set", "v", (1, 2, 3))
    A = make_vset(P, snap, keys)
    Ac = A.complement()

    print(f"  A:        {A}")
    print(f"  ¬A:       {Ac}")
    print(f"  AST(¬A):  {_pp(Ac.predicate)}")
    print()
    # Consistency check: can a snapshot have value(0) = 5? It's in ¬A.
    obs = [(0, 5)]
    narrowing = Ac.narrow(obs, complete=False)
    print(f"  Narrow ¬A by [(0, 5)] consistent? {narrowing.is_consistent()}")
    obs2 = [(0, 2)]  # value 2 IS in A, so should NOT be in ¬A
    narrowing2 = Ac.narrow(obs2, complete=False)
    print(f"  Narrow ¬A by [(0, 2)] consistent? {narrowing2.is_consistent()}")


def demo_4_intersection_narrowing_forces() -> None:
    banner("Demo 4: Intersection narrowing forces the snapshot")
    """The deeper case. Two predicate reads in the *same* tx t0 of two
    *different* predicates. Under SI both reads see the same snapshot.
    We show that the intersection algebra correctly narrows the
    snapshot's free variables — and detects inconsistent observations.

    Setup A (CONSISTENT):
       P1 = (gt v 10)   read returns rows for keys whose value > 10
       P2 = (lt v 20)   read returns rows for keys whose value < 20
       Universe keys 0..2. Snapshot's values free.

       Observation 1 of P1: [(0, 15), (2, 17)]   ⇒ value(0)=15, value(2)=17,
                                                   value(1) ≤ 10
       Observation 2 of P2: [(0, 15), (1, 5), (2, 17)]
                                                ⇒ value(1)=5 (so it's <20)

       The two observations are mutually consistent ONLY if:
         - value(0) = 15  (in both)
         - value(2) = 17  (in both)
         - value(1) ≤ 10 (P1 absence) AND value(1) = 5 (P2 presence) → 5
         - value(1) < 20 (P2 presence) — yes, 5 < 20.

    Setup B (INCONSISTENT):
       Same predicates, but P2 sees [(0,15), (2,17), (3,5)] WITHOUT
       reporting key 1 — but value(1) ≤ 10 (P1 absence) and value(1)
       must NOT be < 20 (P2 absence) → contradiction.

    The VSet algebra detects both correctly: forced values where
    they are forced; UNSAT where the observations clash."""

    keys = (0, 1, 2)

    P1 = ("gt", "v", 10)
    P2 = ("lt", "v", 20)

    # ----- Consistent case -----
    print("  --- Consistent observations ---")
    snap = Snapshot(name="t0_consistent", initial_zero=False)
    A = make_vset(P1, snap, keys)
    B = make_vset(P2, snap, keys)
    obs_A = [(0, 15), (2, 17)]
    obs_B = [(0, 15), (1, 5), (2, 17)]
    print(f"    Obs(P1) = {obs_A}    (P1 = gt v 10)")
    print(f"    Obs(P2) = {obs_B}    (P2 = lt v 20)")
    s = z3.Solver()
    nA = A.narrow(obs_A, solver=s, complete=True)
    nB = B.narrow(obs_B, solver=s, complete=True)
    consistent = s.check() == z3.sat
    print(f"    Combined consistency: {consistent}")
    if consistent:
        for k in keys:
            v = nA.forced_value(k)
            print(f"      forced value at k={k}: {v}")

    # ----- Inconsistent case -----
    print()
    print("  --- Inconsistent observations (P2 omits key 1; P1 says key 1 ≤ 10) ---")
    snap2 = Snapshot(name="t0_incons", initial_zero=False)
    A2 = make_vset(P1, snap2, keys)
    B2 = make_vset(P2, snap2, keys)
    obs_A2 = [(0, 15), (2, 17)]                       # value(1) ≤ 10
    obs_B2 = [(0, 15), (2, 17)]                       # value(1) ≥ 20
    print(f"    Obs(P1) = {obs_A2}    (so value(1) ≤ 10)")
    print(f"    Obs(P2) = {obs_B2}    (so value(1) ≥ 20 — contradiction!)")
    s2 = z3.Solver()
    A2.narrow(obs_A2, solver=s2, complete=True)
    B2.narrow(obs_B2, solver=s2, complete=True)
    consistent2 = s2.check() == z3.sat
    print(f"    Combined consistency: {consistent2}    (expected False)")

    # ----- Bonus: the intersection VSet directly -----
    print()
    print("  --- Direct intersection AST ---")
    AB = A.intersect(B)
    print(f"    Intersection predicate: {_pp(AB.predicate)}")
    print("    (Composed without enumerating any value range.)")


def demo_5_open_universe_emptiness() -> None:
    banner("Demo 5: Symbolic emptiness over an open value universe")
    """Show that we can prove `VSet(P1 ∧ P2)` is empty for some
    predicates — without enumerating values — when P1 ∧ P2 is
    unsatisfiable.

       P1 = (gt v 100), P2 = (lt v 50).
       VSet(P1 ∩ P2) is provably empty: no integer is both > 100 and < 50.
       Z3 discharges this in one symbolic call."""

    snap = Snapshot(name="t0_emp", initial_zero=False)
    keys = (0, 1, 2)

    P1 = ("gt", "v", 100)
    P2 = ("lt", "v", 50)

    A = make_vset(P1, snap, keys)
    B = make_vset(P2, snap, keys)
    AB = A.intersect(B)

    print(f"  AB = {_pp(AB.predicate)}")
    t0 = time.perf_counter()
    is_empty = AB.universal_emptiness_check()
    dt = (time.perf_counter() - t0) * 1000.0
    print(f"  Provably empty? {is_empty}    (Z3 took {dt:.2f}ms)")
    if not is_empty:
        print("  WARNING: expected empty (gt v 100 ∧ lt v 50 has no solution)")

    # Sanity: a *non-empty* intersection should not be flagged as empty.
    P3 = ("gt", "v", 100)
    P4 = ("lt", "v", 200)
    C = make_vset(P3, snap, keys)
    D = make_vset(P4, snap, keys)
    CD = C.intersect(D)
    t0 = time.perf_counter()
    # universal_emptiness_check ties v to value_at(k); without further
    # constraints on the snapshot, value_at(k) is free integer, so
    # there's a witness: pick k=0, v=150, value_at(0)=150. So this
    # should report not-empty.
    is_empty2 = CD.universal_emptiness_check()
    dt = (time.perf_counter() - t0) * 1000.0
    print(f"  CD = {_pp(CD.predicate)}: empty? {is_empty2}    "
          f"(Z3 took {dt:.2f}ms; expected False)")


def demo_6_compare_with_e13() -> None:
    banner("Demo 6: Comparison with E13's existing predicate encoder")
    """E13's `check_si` encodes predicate-read constraints by iterating
    `_full_key_universe(sk, obs, tid, op_idx, observed_by_key)` —
    a *finite* set computed from the skeleton structure. For each
    such key it emits per-key Z3 clauses tying the snapshot's visible
    value to either an observed (k, v) row or to "no key match".

    What E13 does well:
      - For finite key universes, the constraints scale linearly in
        the universe size.
      - Z3 internally reasons over the value variable per-key without
        enumeration — values are integer Z3 vars constrained by
        commit-order.

    What E13 does *not* do:
      - It never represents the predicate VSet as a first-class
        object. The predicate appears only as a guard inside per-key
        clause emission. Two different predicate reads in the same
        tx are encoded as two separate per-key passes — the algebraic
        relationship (intersection / complement) is implicit in the
        SAT solver's reasoning, not in our data structure.
      - It cannot express operations like "narrow VSet(P1) ∩ VSet(P2)"
        without re-running both encoders. The algebra would let us
        compose without re-encoding.

    Conclusion (honest):
      - For the *finite-K* case, the VSet algebra's symbolic operations
        are a clean rewrap of what Z3 already does internally. The
        encoding cost is the same.
      - For the *open-V* case (e.g. gt v 0 over Z) where E13 still
        enumerates V via integer Z3 vars, the VSet algebra and E13
        are equivalent — both rely on Z3's int theory.
      - The genuinely new capability is *predicate-level composition*
        before encoding. We can intersect / complement / project the
        predicate AST, then ask Z3 *one* satisfiability query about
        the composed predicate. E13 has no such API.

    The "set theory beats graphs" claim from H15 is supported in this
    narrow sense: the predicate algebra is operationally tractable
    (one Z3 query per composed predicate), and it's strictly more
    expressive than Elle's closed-predicate enumeration. But it does
    not claim a strict super-set of Z3 by itself — the algebra is
    the *interface* over the existing solver."""

    print("  See docstring above. No new code path; this demo just")
    print("  verifies that the intersection/complement composition is")
    print("  an O(1) operation at the algebra level.")
    print()

    snap = Snapshot(name="t0_cmp", initial_zero=False)
    keys = tuple(range(50))  # 50 keys, otherwise finite

    # Build 5 predicate VSets and intersect them all.
    preds = [
        ("gt", "v", 0),
        ("lt", "v", 1000),
        ("neq", "v", 42),
        ("range", "v", -500, 500),
        ("in_set", "v", (1, 2, 3, 4, 5, 6, 7, 8, 9, 10)),
    ]
    t0 = time.perf_counter()
    vsets = [make_vset(p, snap, keys) for p in preds]
    composed = vsets[0]
    for v in vsets[1:]:
        composed = composed.intersect(v)
    dt_compose = (time.perf_counter() - t0) * 1000.0
    print(f"  Composed 5 VSets via .intersect chain in {dt_compose:.3f}ms")
    print(f"  Final predicate AST depth: {_ast_depth(composed.predicate)}")

    t0 = time.perf_counter()
    is_empty = composed.universal_emptiness_check(value_bound=(-10000, 10000))
    dt_emp = (time.perf_counter() - t0) * 1000.0
    print(f"  Emptiness check on the composed predicate: {is_empty} "
          f"(Z3 {dt_emp:.2f}ms)")
    # Why not empty? gt v 0 ∧ lt v 1000 ∧ neq v 42 ∧ range v [-500,500] ∧
    # in_set {1..10} → values 1..10 except 42 (none of 1..10 are 42),
    # so {1..10} all qualify. Should be NOT empty.

    # Now narrow that composed VSet by a single observation that is
    # in-range and assert forced value at k=0.
    obs = [(0, 7)]
    n = composed.narrow(obs, complete=True)
    print(f"  Narrow by {obs}: consistent={n.is_consistent()}  "
          f"forced_value(0)={n.forced_value(0)}")


def _ast_depth(p) -> int:
    if isinstance(p, (PredAnd, PredOr)):
        return 1 + max(_ast_depth(p.left), _ast_depth(p.right))
    if isinstance(p, PredNot):
        return 1 + _ast_depth(p.inner)
    return 1


def main() -> None:
    demo_1_intersection_finite()
    demo_2_open_universe_narrowing()
    demo_3_complement()
    demo_4_intersection_narrowing_forces()
    demo_5_open_universe_emptiness()
    demo_6_compare_with_e13()
    print()
    print("Demo complete.")


if __name__ == "__main__":
    main()
