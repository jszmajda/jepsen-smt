"""E2 minimal: solver-portfolio comparison (post-RED_TEAM_P2 fix).

For N symbolic-witness skeletons, run the SI witness query through all
three solvers (Z3, cvc5, Yices2) and tabulate model-signature
diversity. Per RED_TEAM_P2, divergence DOES exist on richer skeletons
and non-default seeds; this experiment quantifies how often.

Strong criterion (PLAN.md, post-restructure): on the SAME query, the
three solvers return models that disagree on >= 30% of operation-order
positions across a corpus of skeletons.
"""

from __future__ import annotations

import argparse
import random
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import z3
import cvc5.pythonic as cv

from jepsen_smt.campaign import symbolic_witness_skeleton, _hash_skeleton
from jepsen_smt.model import (
    Op, OpKind, Skeleton, SIEncoding, write_skew, g2_item,
)


def encode_z3(sk: Skeleton, target: str) -> tuple[dict, str]:
    enc = SIEncoding.build(sk)
    enc.solver.add(write_skew(enc) if target == "write-skew" else g2_item(enc))
    if enc.solver.check() != z3.sat:
        return None, ""
    m = enc.solver.model()
    out = {
        "start": [m[v].as_long() for v in enc.start_ts],
        "commit": [m[v].as_long() for v in enc.commit_ts],
        "rf": {f"rf_{k[0]}_{k[1]}": m[v].as_long()
               for k, v in enc.reads_from.items()},
    }

    parts = ["(set-option :produce-models true)\n", "(set-logic QF_LIA)\n"]
    for v in enc.start_ts + enc.commit_ts:
        parts.append(f"(declare-fun {v} () Int)\n")
    for v in enc.aborted:
        parts.append(f"(declare-fun {v} () Bool)\n")
    for v in enc.reads_from.values():
        parts.append(f"(declare-fun {v} () Int)\n")
    for a in enc.solver.assertions():
        parts.append(f"(assert {a.sexpr()})\n")
    parts.append("(check-sat)\n(get-model)\n")
    return out, "".join(parts)


def encode_cvc5(sk: Skeleton, target: str) -> dict | None:
    """Parallel cvc5 encoding via the pythonic API. Mirrors model.py.SIEncoding."""
    N = sk.n_txns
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

    rf = {}
    for i, txn in enumerate(sk.transactions):
        for j, op in enumerate(txn.ops):
            if op.kind != OpKind.READ:
                continue
            rfv = cv.Int(f"rf_{i}_{j}")
            rf[(i, j)] = rfv
            writers = [k for k in sk.writers_of(op.key) if k != i]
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

    for i in range(N):
        for k in range(i + 1, N):
            shared = ({o.key for o in sk.transactions[i].ops if o.kind == OpKind.WRITE}
                      & {o.key for o in sk.transactions[k].ops if o.kind == OpKind.WRITE})
            if shared:
                s.add(cv.Implies(cv.And(cv.Not(aborted[i]), cv.Not(aborted[k])),
                                 cv.Not(cv.And(start[i] < commit[k],
                                               start[k] < commit[i]))))

    # Anomaly predicate
    pair_clauses = []
    if target == "write-skew":
        for i in range(N):
            for k in range(i + 1, N):
                reads_i = {o.key for o in sk.transactions[i].ops if o.kind == OpKind.READ}
                reads_k = {o.key for o in sk.transactions[k].ops if o.kind == OpKind.READ}
                writes_i = {o.key for o in sk.transactions[i].ops if o.kind == OpKind.WRITE}
                writes_k = {o.key for o in sk.transactions[k].ops if o.kind == OpKind.WRITE}
                if (reads_i & reads_k) and writes_i and writes_k and not (writes_i & writes_k) \
                        and (writes_i & reads_k) and (writes_k & reads_i):
                    pair_clauses.append(cv.And(cv.Not(aborted[i]), cv.Not(aborted[k]),
                                               start[i] < commit[k], start[k] < commit[i]))
    elif target == "g2-item":
        for i in range(N):
            for k in range(N):
                if i == k:
                    continue
                reads_i = {o.key for o in sk.transactions[i].ops if o.kind == OpKind.READ}
                reads_k = {o.key for o in sk.transactions[k].ops if o.kind == OpKind.READ}
                writes_i = {o.key for o in sk.transactions[i].ops if o.kind == OpKind.WRITE}
                writes_k = {o.key for o in sk.transactions[k].ops if o.kind == OpKind.WRITE}
                if (reads_i & writes_k) and (reads_k & writes_i):
                    pair_clauses.append(cv.And(cv.Not(aborted[i]), cv.Not(aborted[k]),
                                               start[i] < commit[k], start[k] < commit[i]))
    if pair_clauses:
        s.add(cv.Or(*pair_clauses))
    else:
        s.add(cv.BoolVal(False))

    if s.check() != cv.sat:
        return None
    m = s.model()
    return {
        "start": [m[v].as_long() for v in start],
        "commit": [m[v].as_long() for v in commit],
        "rf": {f"rf_{k[0]}_{k[1]}": m[v].as_long() for k, v in rf.items()},
    }


def encode_yices(smtlib: str) -> dict | None:
    with tempfile.NamedTemporaryFile(mode="w", suffix=".smt2", delete=False) as f:
        f.write(smtlib); path = f.name
    try:
        proc = subprocess.run(["/opt/homebrew/bin/yices-smt2", path],
                              capture_output=True, text=True, timeout=20)
    finally:
        Path(path).unlink(missing_ok=True)
    out = proc.stdout
    sat_line = next((l.strip() for l in out.splitlines()
                     if l.strip() in ("sat", "unsat", "unknown")), None)
    if sat_line != "sat":
        return None
    pat = re.compile(r"\(define-fun (\S+) \(\) (\S+)\s+([^)]+?)\)", re.DOTALL)
    parsed = {}
    for m in pat.finditer(out):
        name, _, val = m.group(1), m.group(2), m.group(3).strip()
        if val.startswith("(- "):
            val = "-" + val[3:].rstrip(")").strip()
        try:
            parsed[name] = int(val)
        except ValueError:
            parsed[name] = val
    return parsed


def signature(model: dict, n_txns: int) -> tuple:
    """Order-tuple over (commit-rank, start-rank, rf-tuple)."""
    if isinstance(model.get("commit"), list):
        commit = model["commit"]
        start = model["start"]
        rf = model["rf"]
    else:
        # Yices: flat dict of name -> value
        commit = [model[f"commit_{i}"] for i in range(n_txns)]
        start = [model[f"start_{i}"] for i in range(n_txns)]
        rf = {k: v for k, v in model.items() if k.startswith("rf_")}
    commit_rank = tuple(sorted(range(len(commit)), key=lambda i: commit[i]))
    start_rank = tuple(sorted(range(len(start)), key=lambda i: start[i]))
    rf_sig = tuple(sorted(rf.items()))
    return (commit_rank, start_rank, rf_sig)


def main(n: int, seed: int) -> int:
    rng = random.Random(seed)
    print(f"E2 minimal: {n} symbolic-witness skeletons through Z3 / cvc5 / Yices2\n")
    targets = ["write-skew", "g2-item"]

    distinct_per_skel: list[int] = []
    z3_yi_diff = 0
    z3_cv_diff = 0
    cv_yi_diff = 0
    all_three_same = 0
    all_three_diff = 0
    valid = 0

    for i in range(n):
        target = targets[rng.randrange(2)]
        out = symbolic_witness_skeleton(rng, target=target)
        if out is None:
            continue
        sk, _, _ = out

        z3_model, smtlib = encode_z3(sk, target)
        if z3_model is None:
            continue
        cv_model = encode_cvc5(sk, target)
        yi_model = encode_yices(smtlib)
        if cv_model is None or yi_model is None:
            continue
        valid += 1

        sigs = {
            "z3": signature(z3_model, sk.n_txns),
            "cvc5": signature(cv_model, sk.n_txns),
            "yices": signature(yi_model, sk.n_txns),
        }
        distinct = len(set(sigs.values()))
        distinct_per_skel.append(distinct)
        if distinct == 1:
            all_three_same += 1
        elif distinct == 3:
            all_three_diff += 1
        if sigs["z3"] != sigs["yices"]:
            z3_yi_diff += 1
        if sigs["z3"] != sigs["cvc5"]:
            z3_cv_diff += 1
        if sigs["cvc5"] != sigs["yices"]:
            cv_yi_diff += 1

    print(f"  valid runs:               {valid}/{n}")
    print(f"  all 3 solvers identical:  {all_three_same}/{valid} "
          f"({100*all_three_same/valid if valid else 0:.0f}%)")
    print(f"  all 3 solvers different:  {all_three_diff}/{valid} "
          f"({100*all_three_diff/valid if valid else 0:.0f}%)")
    print(f"  z3 != cvc5:               {z3_cv_diff}/{valid} "
          f"({100*z3_cv_diff/valid if valid else 0:.0f}%)")
    print(f"  z3 != yices:              {z3_yi_diff}/{valid} "
          f"({100*z3_yi_diff/valid if valid else 0:.0f}%)")
    print(f"  cvc5 != yices:            {cv_yi_diff}/{valid} "
          f"({100*cv_yi_diff/valid if valid else 0:.0f}%)")

    pair_diff_rates = [r / valid if valid else 0
                       for r in (z3_cv_diff, z3_yi_diff, cv_yi_diff)]
    avg_pair = sum(pair_diff_rates) / 3

    print(f"\n  avg pairwise disagreement: {100*avg_pair:.0f}%")
    print(f"\n=== Verdict ===")
    if avg_pair >= 0.30:
        print(f"  STRONG: avg pairwise disagreement {100*avg_pair:.0f}% >= 30% threshold.")
        print(f"  Solver portfolio is a real axis of variation.")
        return 0
    print(f"  WEAK: avg pairwise disagreement {100*avg_pair:.0f}% < 30% threshold.")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("-n", type=int, default=20)
    ap.add_argument("--seed", type=int, default=42)
    a = ap.parse_args()
    sys.exit(main(a.n, a.seed))
