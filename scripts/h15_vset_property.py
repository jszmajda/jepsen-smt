"""H15 cross-validation property test against the E13 boundary corpus.

For each case in `scripts/e13_boundary_map.py`, this script drives both
`inference.classify` (E13's full lattice classifier) and a scoped VSet
narrowing of the predicate reads in the case's observation. The two
checkers answer different questions in general (R1 finding A5 — VSet
narrows over a *fixed* snapshot, while `check_si` searches over snapshot
assignments under SI's start_ts/commit_ts ordering). To cross-validate
their verdicts honestly, this script restricts the VSet check to a
sub-property both classifiers must agree on:

    SUB-PROPERTY: each row in a predicate-read result-set must
    individually satisfy the predicate, regardless of any cross-tx
    snapshot interpretation. If any row violates the predicate (e.g.
    `pr(eq v 100)` returning `[(0, 50)]`), the observation cannot be
    consistent with any isolation level — E13 returns `(none)`, and
    VSet narrowing of that read returns UNSAT (the `explicit_membership_
    constraint(k, v)` cannot be simultaneously SAT with the row-by-row
    predicate evaluation).

The script ALSO classifies each case into:
    - in-scope (sub-property applies): both classifiers should agree
      on the binary "row-validity yes/no" question
    - out-of-scope (cross-tx framing-gap): the case requires reasoning
      VSet doesn't model (commit-order, start_ns/commit_ns, multi-tx
      writer enumeration). For these we report E13's verdict but do
      not cross-check with VSet.

This makes the agreement claim sharp and defensible: it does not
overpromise what VSet can do.
"""
from __future__ import annotations
import sys

import z3

# Path setup so we can import both project modules and the corpus.
sys.path.insert(0, "src")
sys.path.insert(0, "scripts")

from jepsen_smt.inference import classify as e13_classify
from jepsen_smt.vset import (
    VSet, Snapshot, make_vset, py_eval, z3_eval,
    PredAnd, PredOr, PredNot, PredTrue, PredFalse,
)

# Re-import the corpus.
from e13_boundary_map import CASES, normalize


def row_validity_via_vset(predicate, rows) -> bool:
    """Sub-property: every (k, v) in `rows` must satisfy `predicate`.
    Encoded as VSet narrowing: build a fresh Snapshot whose `forced`
    bindings are exactly the rows, build the VSet over the observed
    keys (so `key_universe` is finite and we avoid the A3 open-K
    error), and narrow presence-only (`complete=False`) so we
    don't confuse this with the snapshot-completeness question.

    Returns True iff VSet narrowing is SAT (every row matches).
    Returns False iff UNSAT (at least one row violates the predicate).

    This is exactly the question E13 surfaces for "(none)" cases
    where the only impossibility is a malformed row in the result-set.
    Cross-tx writer enumeration / start_ns / commit_ns are NOT
    relevant to this question — both checkers must agree.

    R3 fix: detect duplicate keys with conflicting values up-front.
    `forced = dict(rows)` would silently collapse `[(0, 5), (0, 7)]` to
    `{0: 7}`, masking a row that the python ground truth correctly
    rejects (or accepts) per-row. A predicate-read result-set with two
    distinct values for the same key is itself impossible under SI's
    snapshot semantics (one snapshot, one value per key) — so we surface
    such a result as VSet-INVALID, matching the per-row python
    evaluation only when py also rejects, and otherwise correctly
    flagging the snapshot-impossibility. We compute the per-row truth
    value separately rather than dict-collapsing rows."""
    if not rows:
        # Vacuously SAT: no rows to validate.
        return True
    # Detect duplicate-key entries with conflicting values. Such a
    # result-set is internally inconsistent (one snapshot cannot bind a
    # key to two values), so VSet narrowing must say UNSAT.
    seen: dict = {}
    for (k, v) in rows:
        if k in seen and seen[k] != v:
            # Two distinct values for the same key in the snapshot.
            # The narrowing would be UNSAT regardless of the predicate.
            return False
        seen[k] = v
    keys = tuple(sorted(seen.keys()))
    # Force the snapshot to bind exactly the (deduped) rows we're
    # validating. After the duplicate-conflict check above, `seen`
    # holds the canonical (k, v) bindings.
    snap = Snapshot(name=f"validate", forced=dict(seen), initial_zero=False)
    vs = make_vset(predicate, snap, key_universe=keys)
    # Pass the deduped rows to narrow, not the originals — duplicate
    # entries with the same value are redundant but harmless; the
    # earlier check already rejected conflicting duplicates.
    n = vs.narrow(tuple(seen.items()), complete=False)
    return n.is_consistent()


def row_validity_via_python(predicate, rows) -> bool:
    """Ground truth: simply evaluate the predicate against each row
    via py_eval. Used to confirm the VSet path agrees with direct
    Python evaluation.

    R3: also detect duplicate-key conflicts (the same key appearing
    twice with different values). Under SI's snapshot semantics, a
    single snapshot can bind a key to only one value, so such a
    result-set is impossible regardless of the predicate. We surface
    this as False to match the VSet path's UNSAT verdict on the same
    input."""
    seen: dict = {}
    for (k, v) in rows:
        if k in seen and seen[k] != v:
            return False
        seen[k] = v
    return all(py_eval(predicate, k, v) for (k, v) in rows)


def case_has_malformed_row(c) -> bool:
    """A case is in scope for the row-validity sub-property iff the
    observation has at least one predicate read whose result-set
    contains a row violating the predicate."""
    for (_tid, _opi), rows in c.observation.predicate_reads.items():
        # Find the predicate by matching tid+op_idx in the skeleton.
        # (Simpler: if rows contain anything, use py_eval ground truth.)
        ops = c.skeleton.transactions[_tid].ops
        if _opi >= len(ops):
            continue
        op = ops[_opi]
        if op.kind.name != "PREDICATE_READ":
            continue
        pred = op.predicate
        for (k, v) in rows:
            if not py_eval(pred, k, v):
                return True
    return False


def collect_predicate_reads(c):
    """Yield (tid, op_idx, predicate, rows) for every predicate read in
    the case's observation."""
    for (tid, opi), rows in c.observation.predicate_reads.items():
        ops = c.skeleton.transactions[tid].ops
        if opi >= len(ops):
            continue
        op = ops[opi]
        if op.kind.name != "PREDICATE_READ":
            continue
        yield (tid, opi, op.predicate, rows)


def regression_a1_forced_value_unbounded() -> tuple[bool, str]:
    """Round-1 A1 regression: `forced_value` previously had a default
    search window of [-1000, +1000] that silently truncated the
    alt-search and returned a wrong forced value when alternatives
    lay outside the window. The post-fix behavior must return None
    on the original failing case.

    Construction: predicate `in_set v {500, 5000}`, snapshot's value(0)
    is constrained to satisfy that predicate, so two distinct values
    (500, 5000) are admissible. forced_value(0) must return None."""
    from jepsen_smt.vset import Snapshot, make_vset, z3_eval, Narrowing
    snap = Snapshot(name="a1_regression", initial_zero=False)
    A = make_vset(("in_set", "v", (500, 5000)), snap, key_universe=(0,))
    s = z3.Solver()
    v = snap.value_at(0)
    s.add(z3_eval(A.predicate, z3.IntVal(0), v))
    n = Narrowing(vset=A, solver=s, observed_rows=(), complete=True)
    fv_default = n.forced_value(0)
    fv_bounded = n.forced_value(0, search_lo=-1000, search_hi=1000)
    if fv_default is None and fv_bounded is None:
        return True, f"OK (unbounded={fv_default}, bounded={fv_bounded})"
    return False, (f"REGRESSION: unbounded returned {fv_default}, "
                   f"bounded returned {fv_bounded}; both must be None")


def regression_a2_initial_zero_observable() -> tuple[bool, str]:
    """Round-1 A2 regression: `Snapshot.initial_zero` was dead — toggling
    it had no observable effect on `narrow` or
    `universal_emptiness_check`. The post-fix behavior must wire it
    through. With predicate (gt v 0) and a finite key universe, an
    initial_zero=True snapshot must report the VSet as empty (every
    value pinned to 0; no value > 0). With initial_zero=False, the
    VSet is not empty."""
    from jepsen_smt.vset import Snapshot, make_vset
    snap_t = Snapshot(name="iz_t", initial_zero=True)
    A_t = make_vset(("gt", "v", 0), snap_t, key_universe=(0, 1, 2))
    snap_f = Snapshot(name="iz_f", initial_zero=False)
    A_f = make_vset(("gt", "v", 0), snap_f, key_universe=(0, 1, 2))
    e_t = A_t.universal_emptiness_check()
    e_f = A_f.universal_emptiness_check()
    if e_t is True and e_f is False:
        return True, f"OK (initial_zero=True empty, =False non-empty)"
    return False, (f"REGRESSION: initial_zero=True empty={e_t} "
                   f"(want True), initial_zero=False empty={e_f} (want False)")


def regression_r3_duplicate_key_rows() -> tuple[bool, str]:
    """Round-3 regression: row_validity_via_vset previously built
    `forced = {k: v for (k, v) in rows}`, silently collapsing duplicate
    keys to the last entry. The red-team R2 witness was
    `pred=(all), rows=[(0,5),(0,7)]` — py says True, vset says False.
    Post-fix, both checkers must agree by treating duplicate-key
    conflicts as snapshot-impossible (False).

    Two sub-cases:
      (a) Conflicting duplicates → both False (snapshot-impossible).
      (b) Identical duplicates → both True if predicate matches
          (`(all)` always matches, so dups with the same value are
          redundant but consistent)."""
    # Sub-case (a): the red-team witness.
    pred_all = ("all",)
    rows_conflict = [(0, 5), (0, 7)]
    py_a = row_validity_via_python(pred_all, rows_conflict)
    vs_a = row_validity_via_vset(pred_all, rows_conflict)
    if py_a is not False or vs_a is not False:
        return False, (f"REGRESSION sub-case (a): conflicting dup rows "
                       f"py={py_a}, vset={vs_a}, want both False")
    # Sub-case (b): identical duplicates should be benign.
    rows_identical = [(0, 5), (0, 5)]
    py_b = row_validity_via_python(pred_all, rows_identical)
    vs_b = row_validity_via_vset(pred_all, rows_identical)
    if py_b is not True or vs_b is not True:
        return False, (f"REGRESSION sub-case (b): identical dup rows "
                       f"py={py_b}, vset={vs_b}, want both True")
    # Sub-case (c): conflicting dups under a more restrictive predicate
    # — agreement on False either way.
    pred_eq = ("eq", "v", 5)
    py_c = row_validity_via_python(pred_eq, rows_conflict)
    vs_c = row_validity_via_vset(pred_eq, rows_conflict)
    if py_c != vs_c or py_c is not False:
        return False, (f"REGRESSION sub-case (c): conflicting dup under "
                       f"eq predicate py={py_c}, vset={vs_c}, want both False")
    return True, ("OK ((all) conflict-dup → both False; identical-dup → "
                  "both True; eq-pred conflict-dup → both False)")


def regression_r3_k_empty_complete_raises() -> tuple[bool, str]:
    """Round-3 regression: narrow(complete=True) with key_universe=()
    and observed_rows that introduce keys outside the universe must
    raise ValueError. The R1 A3 guard handled K=None only; K=() was a
    silent bypass per RED_TEAM_H15_VSET_R2 finding 5.

    Sub-cases:
      (a) K=(), complete=True, rows=[(0, 7)] → must raise (key 0 OOB)
      (b) K=(), complete=True, rows=[]      → vacuous OK (no rows)
      (c) K=(0,), complete=True, rows=[(0, 7)] → OK (key 0 in universe)
      (d) K=(), complete=False, rows=[(0, 7)] → OK (presence-only;
          complete-promise not made)"""
    from jepsen_smt.vset import Snapshot, make_vset
    snap = Snapshot(name="r3_k_empty", initial_zero=False)
    # (a) K=() + rows outside universe + complete=True → must raise.
    A = make_vset(("eq", "v", 7), snap, key_universe=())
    try:
        A.narrow([(0, 7)], complete=True)
    except ValueError:
        pass
    else:
        return False, ("REGRESSION (a): K=() complete=True with "
                       "rows=[(0,7)] did not raise ValueError")
    # (b) K=() + no rows + complete=True → vacuous OK.
    try:
        n_b = A.narrow([], complete=True)
        if not n_b.is_consistent():
            return False, ("REGRESSION (b): K=() complete=True with "
                           "rows=[] is not consistent")
    except ValueError:
        return False, ("REGRESSION (b): K=() complete=True with "
                       "rows=[] should not raise (vacuous)")
    # (c) K=(0,) + rows=[(0, 7)] + complete=True → OK.
    snap2 = Snapshot(name="r3_k_one", initial_zero=False)
    B = make_vset(("eq", "v", 7), snap2, key_universe=(0,))
    try:
        n_c = B.narrow([(0, 7)], complete=True)
        if not n_c.is_consistent():
            return False, ("REGRESSION (c): K=(0,) complete=True with "
                           "rows=[(0,7)] is not consistent")
    except ValueError as e:
        return False, f"REGRESSION (c): unexpected ValueError: {e}"
    # (d) K=() + complete=False + rows=[(0, 7)] → OK (presence-only).
    snap3 = Snapshot(name="r3_k_partial", initial_zero=False)
    C = make_vset(("eq", "v", 7), snap3, key_universe=())
    try:
        n_d = C.narrow([(0, 7)], complete=False)
        if not n_d.is_consistent():
            return False, ("REGRESSION (d): K=() complete=False with "
                           "rows=[(0,7)] is not consistent")
    except ValueError as e:
        return False, f"REGRESSION (d): unexpected ValueError: {e}"
    return True, ("OK (K=() complete=True+rows raises; K=() empty rows "
                  "vacuous; K=(0,) admits rows; complete=False bypass)")


def regression_a3_open_k_complete_raises() -> tuple[bool, str]:
    """Round-1 A3 regression: `narrow(complete=True)` with
    `key_universe=None` previously fell through silently, returning a
    Narrowing(complete=False) with no warning. The post-fix behavior
    must raise ValueError on that branch."""
    from jepsen_smt.vset import Snapshot, make_vset
    snap = Snapshot(name="a3_regression", initial_zero=False)
    A = make_vset(("eq", "v", 7), snap, key_universe=None)
    try:
        A.narrow([(0, 7)], complete=True)
    except ValueError:
        # Also confirm complete=False still works.
        n = A.narrow([(0, 7)], complete=False)
        if n.is_consistent():
            return True, "OK (raises on complete=True open-K, complete=False works)"
        return False, "REGRESSION: complete=False open-K narrowing inconsistent"
    return False, "REGRESSION: complete=True open-K did not raise ValueError"


def main() -> int:
    print(f"H15 cross-validation: {len(CASES)} boundary cases.")
    print("Sub-property: row-validity (every row in pred result must satisfy pred).")
    print()

    print("Round-1 regression tests:")
    a1_ok, a1_msg = regression_a1_forced_value_unbounded()
    print(f"  A1 forced_value soundness: {'PASS' if a1_ok else 'FAIL'}  {a1_msg}")
    a2_ok, a2_msg = regression_a2_initial_zero_observable()
    print(f"  A2 initial_zero observable: {'PASS' if a2_ok else 'FAIL'}  {a2_msg}")
    a3_ok, a3_msg = regression_a3_open_k_complete_raises()
    print(f"  A3 open-K complete=True raises: {'PASS' if a3_ok else 'FAIL'}  {a3_msg}")
    print()
    print("Round-3 regression tests:")
    r3a_ok, r3a_msg = regression_r3_duplicate_key_rows()
    print(f"  R3 duplicate-key rows agreement: {'PASS' if r3a_ok else 'FAIL'}  {r3a_msg}")
    r3b_ok, r3b_msg = regression_r3_k_empty_complete_raises()
    print(f"  R3 K=() complete=True raises:    {'PASS' if r3b_ok else 'FAIL'}  {r3b_msg}")
    regression_pass = a1_ok and a2_ok and a3_ok and r3a_ok and r3b_ok
    print()

    in_scope = 0
    out_of_scope = 0
    pass_count = 0
    fail_count = 0
    divergences = []

    print(f"{'#':3s}  {'case':46s}  {'E13':10s}  {'VSet':6s}  {'PyGT':6s}  {'agree':6s}")
    print("-" * 100)
    for idx, c in enumerate(CASES):
        e13_v = e13_classify(c.observation)
        e13_n = normalize(e13_v.strongest_consistency)

        # Walk every predicate read; the case "VSet says invalid" iff
        # ANY pred-read fails row-validity.
        any_pred_read = False
        any_invalid_vset = False
        any_invalid_py = False
        for (tid, opi, pred, rows) in collect_predicate_reads(c):
            any_pred_read = True
            v_ok = row_validity_via_vset(pred, rows)
            p_ok = row_validity_via_python(pred, rows)
            if not v_ok:
                any_invalid_vset = True
            if not p_ok:
                any_invalid_py = True

        if not any_pred_read:
            # Cases with only point reads — out of scope for this
            # sub-property.
            out_of_scope += 1
            print(f"  {idx+1:2d}  {c.name:44s}  {e13_n:10s}  {'-':6s}  {'-':6s}  "
                  f"{'oos':6s}  (no pred reads)")
            continue

        in_scope += 1
        vset_label = "INVAL" if any_invalid_vset else "VALID"
        py_label = "INVAL" if any_invalid_py else "VALID"

        # Agreement: VSet and PyGT must agree on the row-validity
        # sub-property. (E13 may say "(none)" for OTHER reasons —
        # cross-tx, writer-enum, real-time — that don't apply here.
        # We only assert E13 also says "(none)" if the row-validity
        # sub-property is the *primary* impossibility cause.)
        agrees = (any_invalid_vset == any_invalid_py)
        if agrees:
            pass_count += 1
            agree_str = "PASS"
        else:
            fail_count += 1
            agree_str = "FAIL"
            divergences.append((idx + 1, c.name, e13_n, vset_label, py_label,
                                "row-validity divergence between VSet and Python ground truth"))

        # Stronger cross-check: when VSet says INVALID, E13 MUST say "(none)".
        # The reverse doesn't hold — E13 may say "(none)" for cross-tx reasons
        # VSet doesn't model (the A5 framing gap).
        e13_strong_check = ""
        if any_invalid_vset and e13_n != "(none)":
            e13_strong_check = " ALERT-VSet-INVAL-but-E13-OK"
            divergences.append((idx + 1, c.name, e13_n, vset_label, py_label,
                                "VSet says row invalid, E13 admits — soundness gap?"))
            fail_count += 1

        print(f"  {idx+1:2d}  {c.name:44s}  {e13_n:10s}  {vset_label:6s}  {py_label:6s}  "
              f"{agree_str:6s}{e13_strong_check}")

    print()
    print(f"Summary: {in_scope} in-scope cases, {out_of_scope} out-of-scope.")
    print(f"  PASS: {pass_count}   FAIL: {fail_count}")

    if divergences:
        print()
        print("Divergences:")
        for d in divergences:
            print(f"  case #{d[0]} ({d[1]}): E13={d[2]}, VSet={d[3]}, PyGT={d[4]}")
            print(f"    detail: {d[5]}")

    # Additional sanity: the row-validity check via VSet must always
    # agree with Python ground truth (this is the actual property test
    # — any divergence is a VSet bug).
    overall_ok = fail_count == 0 and regression_pass
    if not regression_pass:
        print()
        print("Round-1 regression check FAILED.")
    return 0 if overall_ok else 1


if __name__ == "__main__":
    sys.exit(main())
