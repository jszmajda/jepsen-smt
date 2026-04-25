"""P1 fast-fail probe (write-skew variant).

The original P1 from PLAN.md targeted Long Fork, but Long Fork is
impossible under SI by construction — under our SUT pivot to
PostgreSQL `REPEATABLE READ`, write skew is the analogous on-the-edge
anomaly we can actually witness end-to-end. This probe gates E1.

What it tests: given a hand-encoded write-skew skeleton, the SMT
witness query produces a model whose schedule, when executed against
PostgreSQL `REPEATABLE READ`, is classified as write-skew by our
oracle. SQLite SERIALIZABLE and PG SERIALIZABLE both classify legal —
the encoder is not false-positive.

Pass criterion: 3/3 SUTs classify as predicted.
Kill criterion: any SUT disagrees with the prediction.
"""

from __future__ import annotations

import sys

import z3

from jepsen_smt.harness import run_postgres, run_sqlite
from jepsen_smt.model import Op, SIEncoding, Skeleton, Transaction, write_skew
from jepsen_smt.oracle import Verdict, classify


SK = Skeleton(
    transactions=[
        Transaction(0, [Op.r(0), Op.r(1), Op.w(1, 100)]),
        Transaction(1, [Op.r(0), Op.r(1), Op.w(0, 200)]),
    ],
    n_keys=2,
)


def main() -> int:
    enc = SIEncoding.build(SK)
    enc.solver.add(write_skew(enc))
    r = enc.solver.check()
    if r != z3.sat:
        print(f"FAIL: SMT witness query returned {r} (expected sat)")
        return 1
    print("ok: SMT witness for write-skew = SAT")

    expectations = [
        ("sqlite-serializable",        run_sqlite,   {},                            Verdict.LEGAL_SI),
        ("postgres-repeatable-read",   run_postgres, {"isolation": "REPEATABLE READ"}, Verdict.WRITE_SKEW),
        ("postgres-serializable",      run_postgres, {"isolation": "SERIALIZABLE"}, Verdict.LEGAL_SI),
    ]
    fails = 0
    for label, runner, kwargs, expected in expectations:
        obs = runner(SK, **kwargs)
        v = classify(obs)
        ok = v.verdict == expected
        marker = "ok" if ok else "FAIL"
        print(f"{marker}: {label}: got {v.verdict.value}, expected {expected.value}")
        if not ok:
            fails += 1
    return 0 if fails == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
