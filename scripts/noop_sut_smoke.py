"""Negative control: run E11's pipeline against a no-op SUT that returns
0 for every read, accepts every write silently, and never aborts.

Per RED_TEAM_E11: a framework that rates this identically to a real
PostgreSQL REPEATABLE READ has a blind spot. Currently the oracle
DOES rate it identically (anomalies surface because reads-don't-equal-
expected-writes); this smoke test makes that limitation observable.

A future fix (write-persistence post-check in the harness) would
distinguish a real SUT from this stub. Until then, the smoke test is
documentation of the framework's known weakness.
"""

from __future__ import annotations

import sys

from jepsen_smt.harness import run_noop_sut, run_postgres
from jepsen_smt.model import Op, Skeleton, Transaction
from jepsen_smt.oracle import Verdict, classify


SK = Skeleton(transactions=[
    Transaction(0, [Op.r(0), Op.r(1), Op.w(1, 100)]),
    Transaction(1, [Op.r(0), Op.r(1), Op.w(0, 200)]),
], n_keys=2)


def main() -> int:
    print("Negative-control smoke test: no-op-SUT vs PG REPEATABLE READ\n")

    obs_noop = run_noop_sut(SK)
    v_noop = classify(obs_noop)
    print(f"  no-op-stub             verdict={v_noop.verdict.value}")
    print(f"    reads:   {dict(obs_noop.reads)}")
    print(f"    aborted: {dict(obs_noop.aborted)}")

    obs_pg = run_postgres(SK, isolation="REPEATABLE READ")
    v_pg = classify(obs_pg)
    print(f"  pg-repeatable-read     verdict={v_pg.verdict.value}")
    print(f"    reads:   {dict(obs_pg.reads)}")
    print(f"    aborted: {dict(obs_pg.aborted)}")

    print("\n=== Verdict ===")
    if v_noop.verdict == v_pg.verdict:
        print(f"  KNOWN LIMITATION: framework rates the no-op stub identically "
              f"to PG-RR ({v_noop.verdict.value}).")
        print(f"  The oracle uses observed reads but doesn't verify writes "
              f"persisted.")
        print(f"  Fix path: harness should query final DB state and confirm "
              f"committed writes are visible.")
        return 1
    print(f"  PASSES: framework distinguishes no-op stub ({v_noop.verdict.value}) "
          f"from PG-RR ({v_pg.verdict.value}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
