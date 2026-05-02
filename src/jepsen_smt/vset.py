"""H15: Symbolic predicate version-set (VSet) algebra.

In Adya's PL-2L formalism, every predicate read of P at tx i has an
associated *version set*:

    VSet(P, i) = {(k, v) : v is the visible value of k at i's snapshot
                          AND P(k, v) is true}.

Under SI two reads of the same P in the same tx must produce the same
VSet (snapshot-consistency). Two predicate reads of different
predicates P1, P2 within the same snapshot satisfy

    VSet(P1, i)  ∩  VSet(P2, i)  =  VSet(λ(k,v). P1(k,v) ∧ P2(k,v), i)
    VSet(P1, i)  ∪  VSet(P2, i)  =  VSet(λ(k,v). P1(k,v) ∨ P2(k,v), i)
    Universe   \\  VSet(P, i)    =  VSet(λ(k,v). ¬P(k,v), i)

Elle's `closed-predicate` checker handles a closed-world subset where
the universe is finite and version sets can be enumerated explicitly.
This module implements VSet operations *symbolically* — predicates
encoded as λ-functions both at the Python level (for finite-domain
checks and for emitting per-key SMT clauses) and at the Z3 level (as
predicates over universally-quantified variables, for genuinely
infinite domains).

The intent: make set theory the first-class object — intersect /
project / complement / narrow predicates without ever materializing
the version set as a finite enumeration when the universe doesn't
admit it.

This is a *prototype*. See H15_VSET_DEMO.md for an honest assessment of
what's symbolic vs. what's deferred enumeration, and how this relates
to the existing predicate encoder in `inference.py`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Optional, Iterable, Sequence

import z3


# ---------------------------------------------------------------------
# Predicate algebra: a small AST that the VSet code consumes both for
# Python-level evaluation and Z3-level encoding. Reuses the project's
# existing tuple-shaped Predicate vocabulary plus AND/OR/NOT combinators.
# ---------------------------------------------------------------------


# A SymbolicPredicate is either a leaf tuple in the project's existing
# vocabulary (see model.predicate_matches) or one of the combinators below.

@dataclass(frozen=True)
class PredAnd:
    left: object
    right: object


@dataclass(frozen=True)
class PredOr:
    left: object
    right: object


@dataclass(frozen=True)
class PredNot:
    inner: object


@dataclass(frozen=True)
class PredTrue:
    pass


@dataclass(frozen=True)
class PredFalse:
    pass


SymbolicPredicate = object  # tuple | PredAnd | PredOr | PredNot | PredTrue | PredFalse


def py_eval(pred: SymbolicPredicate, k: int, v: int) -> bool:
    """Evaluate a symbolic predicate against a concrete (k, v) row."""
    if isinstance(pred, PredTrue):
        return True
    if isinstance(pred, PredFalse):
        return False
    if isinstance(pred, PredAnd):
        return py_eval(pred.left, k, v) and py_eval(pred.right, k, v)
    if isinstance(pred, PredOr):
        return py_eval(pred.left, k, v) or py_eval(pred.right, k, v)
    if isinstance(pred, PredNot):
        return not py_eval(pred.inner, k, v)
    # Leaf tuple form.
    op = pred[0]
    if op == "all":
        return True
    field_ref = pred[1]
    field_val = k if field_ref == "k" else v
    if op == "eq":
        return field_val == pred[2]
    if op == "neq":
        return field_val != pred[2]
    if op == "gt":
        return field_val > pred[2]
    if op == "lt":
        return field_val < pred[2]
    if op == "range":
        return pred[2] <= field_val <= pred[3]
    if op == "in_set":
        return field_val in pred[2]
    raise ValueError(f"unknown predicate kind: {op}")


def z3_eval(pred: SymbolicPredicate, k_expr, v_expr):
    """Lower a symbolic predicate to a Z3 BoolRef over (k_expr, v_expr).

    `k_expr` and `v_expr` may be Z3 IntRef values (variables or
    constants). Returned BoolRef is suitable for `s.add(...)` or
    `ForAll([...], ...)` quantification. This is the path used for the
    *genuinely symbolic* (open-universe) case: we never enumerate the
    integers; Z3 reasons about the predicate as a constraint."""
    if isinstance(pred, PredTrue):
        return z3.BoolVal(True)
    if isinstance(pred, PredFalse):
        return z3.BoolVal(False)
    if isinstance(pred, PredAnd):
        return z3.And(z3_eval(pred.left, k_expr, v_expr),
                      z3_eval(pred.right, k_expr, v_expr))
    if isinstance(pred, PredOr):
        return z3.Or(z3_eval(pred.left, k_expr, v_expr),
                     z3_eval(pred.right, k_expr, v_expr))
    if isinstance(pred, PredNot):
        return z3.Not(z3_eval(pred.inner, k_expr, v_expr))
    op = pred[0]
    if op == "all":
        return z3.BoolVal(True)
    field_ref = pred[1]
    field_expr = k_expr if field_ref == "k" else v_expr
    if op == "eq":
        return field_expr == pred[2]
    if op == "neq":
        return field_expr != pred[2]
    if op == "gt":
        return field_expr > pred[2]
    if op == "lt":
        return field_expr < pred[2]
    if op == "range":
        return z3.And(field_expr >= pred[2], field_expr <= pred[3])
    if op == "in_set":
        if not pred[2]:
            return z3.BoolVal(False)
        return z3.Or(*[field_expr == c for c in pred[2]])
    raise ValueError(f"unknown predicate kind: {op}")


# ---------------------------------------------------------------------
# Snapshot model: the read context a VSet is anchored to.
#
# A snapshot exposes value_at(k) -> Z3 IntRef: the visible value of
# key k at this snapshot. The snapshot owns the constraints that link
# value_at(k) to the underlying database state (writers, commit order,
# etc.) — that part is handled by the caller, often by reusing E13's
# encoder. For this prototype we provide a minimal Snapshot that takes
# a dict of forced value bindings and synthesizes Z3 vars for the rest.
# ---------------------------------------------------------------------


@dataclass
class Snapshot:
    """A symbolic snapshot. value_at(k) yields a Z3 IntRef that other
    constraints can link to the underlying database. `forced` maps a
    key to a known-fixed value; un-forced keys get a fresh Z3 variable
    that the SMT solver may bind freely (subject to additional
    constraints from VSet narrowing)."""

    name: str
    forced: dict = field(default_factory=dict)
    _vars: dict = field(default_factory=dict)
    # Whether un-forced keys are unconstrained (free-universe) or
    # constrained-to-an-initial-zero (a poor man's stand-in for the
    # E13 "no committed writer before snapshot" condition).
    initial_zero: bool = False

    def value_at(self, k: int):
        if k in self.forced:
            return z3.IntVal(self.forced[k])
        if k not in self._vars:
            v = z3.Int(f"snap_{self.name}_v_{k}")
            self._vars[k] = v
        return self._vars[k]

    def initial_constraint_for(self, k: int):
        """Return the Z3 constraint attached to value_at(k), if any."""
        if k in self.forced:
            return z3.BoolVal(True)
        if self.initial_zero:
            return self.value_at(k) == 0
        return z3.BoolVal(True)


# ---------------------------------------------------------------------
# VSet: the symbolic version set itself.
#
# Membership of (k, v) is the conjunction "predicate matches (k, v)
# AND value_at(k) at this snapshot equals v". Operations on VSets
# manipulate the predicate AST and (for narrow) push observation
# constraints into a Z3 solver, returning the refined VSet.
# ---------------------------------------------------------------------


@dataclass
class VSet:
    """Symbolic version set: { (k, v) : pred(k, v) ∧ value_at(k) = v }
    over a snapshot. The optional `key_universe` is a finite iterable
    of candidate keys for operations that need to enumerate (e.g.
    converting to a finite extension for printing). When None, the
    universe is treated as Z (all integers) — symbolic only."""

    predicate: SymbolicPredicate
    snapshot: Snapshot
    key_universe: Optional[Sequence[int]] = None

    # ----- algebra -----

    def intersect(self, other: "VSet") -> "VSet":
        """VSet1 ∩ VSet2 = { (k,v) : P1(k,v) ∧ P2(k,v) ∧ value(k)=v }.

        Both VSets must be over the same snapshot (otherwise the value-
        at-k consistency between them is not implied). Returns a new
        symbolic VSet with the conjoined predicate and the merged
        universe (intersection if both finite, else None)."""
        if other.snapshot is not self.snapshot:
            raise ValueError(
                "intersect: VSets are over different snapshots; the "
                "value-at-key correlation between them is not implied. "
                "Use cross_snapshot_intersect to model two reads of "
                "different snapshots and emit a co-snapshot constraint.")
        u = _merge_universe(self.key_universe, other.key_universe, mode="and")
        return VSet(PredAnd(self.predicate, other.predicate), self.snapshot, u)

    def union(self, other: "VSet") -> "VSet":
        """VSet1 ∪ VSet2 = { (k,v) : (P1 ∨ P2)(k,v) ∧ value(k)=v }."""
        if other.snapshot is not self.snapshot:
            raise ValueError("union: VSets are over different snapshots")
        u = _merge_universe(self.key_universe, other.key_universe, mode="or")
        return VSet(PredOr(self.predicate, other.predicate), self.snapshot, u)

    def complement(self) -> "VSet":
        """Universe \\ VSet = { (k,v) : ¬P(k,v) ∧ value(k)=v }.

        The complement is taken relative to the *full row universe* —
        every (k, value_at(k)) pair, regardless of whether some other
        VSet's predicate holds. Concretely, the new VSet's predicate is
        the negation of the original; the snapshot/universe carry over."""
        return VSet(PredNot(self.predicate), self.snapshot, self.key_universe)

    def project(self, keys: Iterable[int]) -> "VSet":
        """VSet ↾ K = { (k, v) ∈ VSet : k ∈ K }."""
        keys = tuple(sorted(set(keys)))
        return VSet(self.predicate, self.snapshot, keys)

    # ----- finite materialization & narrowing -----

    def explicit_membership_constraint(self, k: int, v: int):
        """Return the Z3 BoolRef asserting (k, v) ∈ self."""
        return z3.And(z3_eval(self.predicate, z3.IntVal(k), z3.IntVal(v)),
                      self.snapshot.value_at(k) == v)

    def explicit_absence_constraint(self, k: int):
        """Return the Z3 BoolRef asserting (k, *) ∉ self — i.e., for
        the visible value v* = value_at(k), the predicate doesn't hold.
        Note this is the row-absence-from-the-VSet condition, not key
        absence from the universe."""
        v_star = self.snapshot.value_at(k)
        return z3.Not(z3_eval(self.predicate, z3.IntVal(k), v_star))

    def universal_emptiness_check(self, solver: Optional[z3.Solver] = None,
                                  value_bound: Optional[tuple[int, int]] = None) -> bool:
        """Is this VSet provably empty? Uses Z3 to ask whether
        ∃ k, v. (k, v) ∈ VSet is unsatisfiable, *symbolically*. If
        `key_universe` is finite the question is restricted to it.
        If `value_bound` is supplied, also restricts the value range —
        useful for proving emptiness of a restricted-domain VSet
        without enumeration.

        Round-2 (A2): when `key_universe` is finite and the snapshot
        has `initial_zero=True`, each key in the universe also adds
        `snapshot.initial_constraint_for(kk)` — so the emptiness check
        honors the snapshot's "all values default to 0" hint. Without
        this, the flag would have no observable effect on emptiness
        (R1 A2). With `key_universe=None` the flag has no effect (no
        keys to attach to)."""
        s = solver if solver is not None else z3.Solver()
        s.push()
        try:
            k = z3.Int(f"_emp_k_{id(self)}")
            v = z3.Int(f"_emp_v_{id(self)}")
            if self.key_universe is not None:
                s.add(z3.Or(*[k == kk for kk in self.key_universe]))
                # Plumb initial_zero (A2 fix): every universe key gets
                # its snapshot initial constraint, even if not the
                # eventual witness key. This is what makes the flag
                # observable: under initial_zero=True every value_at(kk)
                # is pinned to 0, so a predicate like (gt v 0) finds no
                # witness and emptiness returns True.
                for kk in self.key_universe:
                    s.add(self.snapshot.initial_constraint_for(kk))
            if value_bound is not None:
                lo, hi = value_bound
                s.add(k >= lo, k <= hi)  # bound on key range
                s.add(v >= lo, v <= hi)
            s.add(z3_eval(self.predicate, k, v))
            # Tie v to value_at(k): for membership the snapshot's value
            # for k equals v. Without this, "v exists" is trivially true
            # for satisfiable predicates; *with* this, only those v that
            # the snapshot actually takes can witness membership.
            if self.key_universe is not None:
                clauses = []
                for kk in self.key_universe:
                    clauses.append(z3.And(k == kk,
                                          self.snapshot.value_at(kk) == v))
                s.add(z3.Or(*clauses))
            return s.check() == z3.unsat
        finally:
            s.pop()

    def narrow(self, observed_rows: Sequence[tuple[int, int]],
               solver: Optional[z3.Solver] = None,
               complete: bool = True) -> "Narrowing":
        """Push the observation `observed_rows = [(k1,v1), …]` through
        the VSet: each row asserts (k, v) ∈ VSet (and equivalently
        forces value_at(k) = v). If `complete` is True, also assert
        that *no other* row is in the VSet — ∀ (k, v_at(k)) ∈
        Universe-of-snapshot, k ∉ {observed keys} → ¬P(k, v_at(k)).
        Returns a Narrowing carrying the assembled solver and the
        residual constraints. The solver state captures what the
        snapshot must look like under this observation.

        Round-2 (A3): when `complete=True` and `key_universe is None`
        (open key universe), this method now raises ValueError rather
        than silently returning a partial narrowing. The previous
        behavior fell through a `pass` branch with no warning,
        producing a `Narrowing(complete=False)` despite the caller's
        request. To opt into a partial (presence-only) open-K
        narrowing, set `complete=False` explicitly. To get a complete
        narrowing, supply a finite `key_universe` on the VSet.

        Round-2 (A2): if the snapshot was constructed with
        `initial_zero=True`, each key in the universe (whether
        observed or not) gets the additional constraint
        `value_at(kk) == 0` (modulo a forced binding) — i.e. the
        snapshot's "no committed writer before this snapshot" hint
        is now wired in. With `key_universe=None` the flag has no
        effect (no keys to attach the constraint to)."""
        if complete and self.key_universe is None:
            raise ValueError(
                "narrow(complete=True) requires a finite key_universe; "
                "got key_universe=None. Either project the VSet onto a "
                "finite key set first, or call narrow(complete=False) "
                "to do a presence-only narrowing. (Round-2 fix for "
                "RED_TEAM_H15_VSET A3.)")
        if complete and self.key_universe is not None:
            # R3 fix (RED_TEAM_H15_VSET_R2 finding 5): observed_rows
            # whose keys lie outside the declared `key_universe`
            # contradict the "complete=True" promise that the universe
            # is the full domain. Previously, an empty K=() with
            # rows=[(0, 7)] silently asserted a row at key 0 even
            # though 0 was not in the universe — internally consistent
            # for the solver but a misuse of the API. Reject up front.
            universe_set = set(self.key_universe)
            for (k, _) in observed_rows:
                if k not in universe_set:
                    raise ValueError(
                        f"narrow(complete=True): observed row at key "
                        f"{k} is not in the declared key_universe "
                        f"{self.key_universe!r}. Either expand the "
                        f"universe or call narrow(complete=False) "
                        f"for presence-only narrowing. (Round-3 fix "
                        f"for RED_TEAM_H15_VSET_R2 K=() corner.)")
        s = solver if solver is not None else z3.Solver()
        for (k, v) in observed_rows:
            s.add(self.explicit_membership_constraint(k, v))
            # Also assert the snapshot-value: if the predicate already
            # depends on v, the explicit_membership_constraint covers
            # this; we add it separately so the residual reasoning is
            # crisp.
            s.add(self.snapshot.value_at(k) == v)
        if complete:
            observed_keys = {k for (k, _) in observed_rows}
            assert self.key_universe is not None  # checked above
            for kk in self.key_universe:
                # Plumb the snapshot's `initial_zero` hint (Round-2
                # A2 fix). For un-forced keys this asserts the
                # snapshot value is 0; for forced keys it's a no-op.
                s.add(self.snapshot.initial_constraint_for(kk))
                if kk in observed_keys:
                    continue
                s.add(self.explicit_absence_constraint(kk))
        return Narrowing(vset=self, solver=s, observed_rows=tuple(observed_rows),
                         complete=complete)

    # ----- pretty -----

    def __repr__(self) -> str:
        return (f"VSet(pred={_pp(self.predicate)}, snap={self.snapshot.name!r},"
                f" universe={self.key_universe})")


def _merge_universe(a, b, mode: str) -> Optional[tuple]:
    """Merge two key universes. mode='and' → intersection;
    mode='or' → union. Either being None (open) propagates."""
    if a is None or b is None:
        return None
    sa = set(a)
    sb = set(b)
    if mode == "and":
        return tuple(sorted(sa & sb))
    return tuple(sorted(sa | sb))


def _pp(pred) -> str:
    if isinstance(pred, PredAnd):
        return f"({_pp(pred.left)} ∧ {_pp(pred.right)})"
    if isinstance(pred, PredOr):
        return f"({_pp(pred.left)} ∨ {_pp(pred.right)})"
    if isinstance(pred, PredNot):
        return f"¬{_pp(pred.inner)}"
    if isinstance(pred, PredTrue):
        return "⊤"
    if isinstance(pred, PredFalse):
        return "⊥"
    return repr(pred)


# ---------------------------------------------------------------------
# Narrowing: the result of pushing an observation into a VSet.
# ---------------------------------------------------------------------


@dataclass
class Narrowing:
    """Result of narrowing a VSet by an observation.

    The solver state captures the constraints under which the VSet
    must hold to admit the observation. Two questions are interesting:

      - is_consistent(): does any snapshot satisfy the constraints?
      - forced_value(k): does the snapshot's value at k take a single
        forced value across all consistent assignments?
    """

    vset: VSet
    solver: z3.Solver
    observed_rows: tuple
    complete: bool  # whether the absence side was fully encoded

    def is_consistent(self) -> bool:
        return self.solver.check() == z3.sat

    def forced_value(self, k: int, search_lo: Optional[int] = None,
                     search_hi: Optional[int] = None) -> Optional[int]:
        """If the snapshot's value at k is uniquely forced under the
        narrowing, return that integer; otherwise None.

        Uses the *quantifier-free* "exists a different witness"
        check: forced ⟺ unsat(∃ v_alt. v_alt ≠ v_candidate ∧
        snapshot_consistent(v_alt)).

        Implementation: ask Z3 for one model, then ask whether a
        different value of value_at(k) is also consistent. Two SAT calls.

        Soundness (post round-2 fix, A1):
          - By default the alternative-search probe is **unbounded**:
            we ask Z3 directly whether `v_expr != v_int` is satisfiable
            under the narrowing's existing constraints, with no
            artificial range cap. Z3's int theory handles this cleanly
            for the predicate vocabulary in this module (eq, neq, gt,
            lt, range, in_set, all + AND/OR/NOT combinators) — the
            second SAT call returns SAT iff a genuine alternative
            exists, regardless of magnitude. Round-1 attacked the
            previous default (-1000, +1000) with `in_set v {500, 5000}`
            and showed the function returned `500` when both 500 and
            5000 were admissible. The unbounded probe answers `None`.
          - If the caller passes explicit `search_lo`/`search_hi`, the
            probe is bounded by that window AND we additionally require
            the unbounded probe to also be UNSAT. If the unbounded
            probe is SAT (an alt exists somewhere) we return None even
            if the bounded probe is UNSAT. The bounded form is
            therefore *always* a conservative refinement: it can only
            return `v_int` (forced) when v_int is genuinely forced, or
            `None`. It cannot return a wrong forced value.
            The bounded form is retained for callers who want a fast
            heuristic that returns None quickly without paying for an
            unbounded SAT call (rare in practice; included for
            completeness)."""
        s = self.solver
        s.push()
        try:
            if s.check() != z3.sat:
                return None
            m = s.model()
            v_expr = self.vset.snapshot.value_at(k)
            # Get the model's binding. If v_expr is a constant
            # (forced), m.eval gives that constant directly.
            v_val = m.eval(v_expr, model_completion=True)
            try:
                v_int = v_val.as_long()
            except Exception:
                return None
            # Search for an alternative — UNBOUNDED. This is the
            # soundness-critical step. If Z3 says SAT, an alt exists;
            # we return None. If UNSAT, no alt exists — v_int is
            # forced. No range cap.
            s.push()
            try:
                s.add(v_expr != v_int)
                unbounded_result = s.check()
            finally:
                s.pop()
            if unbounded_result != z3.unsat:
                # An alternative exists somewhere — not forced.
                return None
            # Unbounded probe says forced. If the caller also asked for
            # a bounded heuristic, run it as a (redundant) sanity
            # check; the bounded probe must also be UNSAT for us to
            # return v_int. (Both UNSAT ⇒ truly forced.)
            if search_lo is not None or search_hi is not None:
                s.push()
                try:
                    s.add(v_expr != v_int)
                    if search_lo is not None:
                        s.add(v_expr >= search_lo)
                    if search_hi is not None:
                        s.add(v_expr <= search_hi)
                    if s.check() != z3.unsat:
                        # Should not happen given the unbounded probe
                        # was UNSAT (a bounded subset can't be SAT if
                        # the unbounded super-set is UNSAT), but guard
                        # against logic errors by returning None.
                        return None
                finally:
                    s.pop()
            return v_int
        finally:
            s.pop()

    def admits(self, k: int, v: int) -> bool:
        """Is the value v at key k admissible under this narrowing?"""
        s = self.solver
        s.push()
        try:
            s.add(self.vset.snapshot.value_at(k) == v)
            return s.check() == z3.sat
        finally:
            s.pop()


# ---------------------------------------------------------------------
# Convenience: build a VSet from a project-style tuple predicate.
# ---------------------------------------------------------------------


def make_vset(pred_tuple, snapshot: Snapshot,
              key_universe: Optional[Sequence[int]] = None) -> VSet:
    return VSet(predicate=pred_tuple, snapshot=snapshot,
                key_universe=tuple(key_universe) if key_universe is not None else None)


# ---------------------------------------------------------------------
# Honest assessment helpers: report whether an operation discharged
# symbolically or fell back to enumeration.
# ---------------------------------------------------------------------


@dataclass
class OperationReport:
    name: str
    kind: str  # "symbolic" | "enumerated" | "hybrid"
    detail: str = ""
