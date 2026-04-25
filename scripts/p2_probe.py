"""P2 fast-fail probe: do Z3 and Yices2 (and cvc5 via the pythonic API)
return structurally different models on the same SI write-skew witness
problem?

This gates E2. The kill criterion (per PLAN.md): the solvers return the
same canonical model on >80% of skeletons → solver diversity isn't there
to exploit.

Approach:
- Build the SI write-skew witness problem for the canonical 2-tx skeleton.
- Encode three times in three solvers using parallel APIs (Z3, cvc5
  pythonic, yices-smt2 binary via SMT-LIB dump).
- Pull each solver's first model. Compare structurally on the variables
  that matter: start_ts, commit_ts, reads_from.
"""

from __future__ import annotations

import subprocess
import tempfile
import re
from pathlib import Path

import z3
import cvc5.pythonic as cv

from jepsen_smt.model import (
    Op, OpKind, Skeleton, Transaction, SIEncoding, write_skew,
)


SK = Skeleton(
    transactions=[
        Transaction(0, [Op.r(0), Op.r(1), Op.w(1, 100)]),
        Transaction(1, [Op.r(0), Op.r(1), Op.w(0, 200)]),
    ],
    n_keys=2,
)


def z3_solve_and_dump():
    enc = SIEncoding.build(SK)
    enc.solver.add(write_skew(enc))
    if enc.solver.check() != z3.sat:
        raise RuntimeError("Z3 unsat — encoding bug")
    m = enc.solver.model()
    out = {
        "start_ts": [m[v].as_long() for v in enc.start_ts],
        "commit_ts": [m[v].as_long() for v in enc.commit_ts],
        "reads_from": {f"rf_{k[0]}_{k[1]}": m[var].as_long()
                       for k, var in enc.reads_from.items()},
    }
    # Build standard SMT-LIB for Yices (which doesn't accept Z3's
    # model-add extension that solver.sexpr() emits). Yices also
    # requires :produce-models BEFORE :set-logic.
    parts = ["(set-option :produce-models true)\n",
             "(set-logic QF_LIA)\n"]
    for v in enc.start_ts + enc.commit_ts:
        parts.append(f"(declare-fun {v} () Int)\n")
    for v in enc.aborted:
        parts.append(f"(declare-fun {v} () Bool)\n")
    for v in enc.reads_from.values():
        parts.append(f"(declare-fun {v} () Int)\n")
    for a in enc.solver.assertions():
        parts.append(f"(assert {a.sexpr()})\n")
    parts.append("(check-sat)\n(get-model)\n")
    smtlib = "".join(parts)
    return out, smtlib


def cvc5_solve():
    """Re-encode the SI write-skew problem using cvc5.pythonic.

    The pythonic API mimics Z3's so the encoding is nearly identical;
    we don't share code with model.py to keep the comparison clean
    (each solver gets its own encoding-from-skeleton).
    """
    N = SK.n_txns
    TS = max(2 * N + 2, 6)

    start = [cv.Int(f"start_{i}") for i in range(N)]
    commit = [cv.Int(f"commit_{i}") for i in range(N)]
    aborted = [cv.Bool(f"aborted_{i}") for i in range(N)]
    s = cv.Solver()
    s.set("produce-models", "true")

    for i in range(N):
        s.add(start[i] >= 0, start[i] < TS)
        s.add(commit[i] >= 0, commit[i] < TS)
        s.add(start[i] < commit[i])
        s.add(aborted[i] == False)
    s.add(cv.Distinct(*commit))
    s.add(cv.Distinct(*start))

    rf: dict[tuple[int,int], object] = {}
    for i, txn in enumerate(SK.transactions):
        for j, op in enumerate(txn.ops):
            if op.kind != OpKind.READ:
                continue
            rfv = cv.Int(f"rf_{i}_{j}")
            rf[(i, j)] = rfv
            writers = [k for k in SK.writers_of(op.key) if k != i]
            if writers:
                s.add(cv.Or(rfv == -1, *[rfv == k for k in writers]))
                for k in writers:
                    s.add(cv.Implies(rfv == k,
                          cv.And(commit[k] < start[i],
                                 cv.Not(aborted[k]),
                                 *[cv.Or(commit[m] <= commit[k],
                                         commit[m] >= start[i],
                                         aborted[m])
                                   for m in writers if m != k])))
                s.add(cv.Implies(rfv == -1,
                      cv.And(*[cv.Or(commit[k] >= start[i], aborted[k])
                               for k in writers])))
            else:
                s.add(rfv == -1)

    # WW conflict prevention for shared write keys
    for i in range(N):
        for k in range(i + 1, N):
            shared = ({o.key for o in SK.transactions[i].ops if o.kind == OpKind.WRITE}
                      & {o.key for o in SK.transactions[k].ops if o.kind == OpKind.WRITE})
            if shared:
                s.add(cv.Implies(cv.And(cv.Not(aborted[i]), cv.Not(aborted[k])),
                                 cv.Not(cv.And(start[i] < commit[k],
                                               start[k] < commit[i]))))

    # write-skew predicate (concurrent + both committed for the right pair)
    pair_clauses = []
    for i in range(N):
        for k in range(i + 1, N):
            reads_i = {o.key for o in SK.transactions[i].ops if o.kind == OpKind.READ}
            reads_k = {o.key for o in SK.transactions[k].ops if o.kind == OpKind.READ}
            writes_i = {o.key for o in SK.transactions[i].ops if o.kind == OpKind.WRITE}
            writes_k = {o.key for o in SK.transactions[k].ops if o.kind == OpKind.WRITE}
            if (reads_i & reads_k) and (writes_i and writes_k) and not (writes_i & writes_k) \
                    and (writes_i & reads_k) and (writes_k & reads_i):
                pair_clauses.append(cv.And(
                    cv.Not(aborted[i]), cv.Not(aborted[k]),
                    start[i] < commit[k], start[k] < commit[i]))
    if pair_clauses:
        s.add(cv.Or(*pair_clauses))
    else:
        # Per RED_TEAM_P2 finding: when no qualifying pair exists, the
        # anomaly predicate is vacuously False; cvc5's pythonic API drops
        # an empty Or() silently, returning sat without the assertion.
        # Z3 and Yices handle this correctly via z3.BoolVal(False).
        s.add(cv.BoolVal(False))

    if s.check() != cv.sat:
        raise RuntimeError("cvc5 unsat")
    m = s.model()
    return {
        "start_ts": [m[v].as_long() for v in start],
        "commit_ts": [m[v].as_long() for v in commit],
        "reads_from": {f"rf_{k[0]}_{k[1]}": m[var].as_long()
                       for k, var in rf.items()},
    }


def yices_solve(smtlib: str) -> dict | None:
    """Dump SMT-LIB to a temp file and ask yices-smt2 to solve."""
    with tempfile.NamedTemporaryFile(mode="w", suffix=".smt2", delete=False) as f:
        f.write(smtlib)
        path = f.name
    try:
        proc = subprocess.run(["/opt/homebrew/bin/yices-smt2", path],
                              capture_output=True, text=True, timeout=30)
    finally:
        Path(path).unlink(missing_ok=True)
    out = proc.stdout
    # Yices may emit non-fatal warnings before sat; find the first sat/unsat line.
    sat_line = None
    for line in out.splitlines():
        if line.strip() in ("sat", "unsat", "unknown"):
            sat_line = line.strip()
            break
    if sat_line != "sat":
        return None
    # Parse "(define-fun NAME () TYPE VALUE)" forms
    pattern = re.compile(r"\(define-fun (\S+) \(\) (\S+)\s+([^)]+?)\)", re.DOTALL)
    parsed: dict[str, object] = {}
    for m in pattern.finditer(out):
        name, _ty, val = m.group(1), m.group(2), m.group(3).strip()
        # Negative numbers come as "(- 1)"
        if val.startswith("(- "):
            val = "-" + val[3:].rstrip(")").strip()
        try:
            parsed[name] = int(val)
        except ValueError:
            parsed[name] = val
    N = SK.n_txns
    return {
        "start_ts": [parsed.get(f"start_{i}") for i in range(N)],
        "commit_ts": [parsed.get(f"commit_{i}") for i in range(N)],
        "reads_from": {k: v for k, v in parsed.items() if k.startswith("rf_")},
    }


def model_signature(m):
    """Reduce a model to an order-tuple for structural comparison."""
    # Order by commit_ts: who committed when.
    commit = m["commit_ts"]
    order = sorted(range(len(commit)), key=lambda i: commit[i])
    # Pair structure: (commit-order, start-order)
    start_order = sorted(range(len(m["start_ts"])), key=lambda i: m["start_ts"][i])
    rf_signature = tuple(sorted(m["reads_from"].items()))
    return (tuple(order), tuple(start_order), rf_signature)


def main():
    print("=== P2 probe: solver model diversity on SI write-skew witness ===\n")
    z3_model, smtlib = z3_solve_and_dump()
    cvc5_model = cvc5_solve()
    yices_model = yices_solve(smtlib)

    print("Z3:    ", z3_model)
    print("cvc5:  ", cvc5_model)
    print("Yices: ", yices_model)

    if yices_model is None:
        print("\nyices-smt2 reported unsat or failed to parse.")
        return 1

    sig_z3 = model_signature(z3_model)
    sig_cv = model_signature(cvc5_model)
    sig_yi = model_signature(yices_model)

    print(f"\nZ3 signature:    {sig_z3}")
    print(f"cvc5 signature:  {sig_cv}")
    print(f"Yices signature: {sig_yi}")

    distinct = len({sig_z3, sig_cv, sig_yi})
    print(f"\nDistinct signatures across solvers: {distinct}/3")
    if distinct == 1:
        print("VERDICT: All three solvers converge to identical model.")
        print("         Solver diversity is NOT there to exploit on this problem.")
        return 0
    print(f"VERDICT: {distinct} distinct models — solver diversity exists.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
