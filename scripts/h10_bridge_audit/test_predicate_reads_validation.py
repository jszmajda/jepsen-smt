"""F3 regression probe — harness-side validation of `predicate_reads`.

R2 (RED_TEAM_H10_BRIDGE_R2.md) demonstrated that the bridge's silent
default for missing `(tid, op_idx)` keys in `predicate_reads`
materially flips verdicts when the correct result is non-empty
(e.g. `:strict-serializable` → `:serializable` for an
INSERT→pred-read realtime chain). The R2 framing 'harness layer's
job' was vacuous because no harness-side validation existed.

R3 added validation in
`src/jepsen_smt/elle_bridge.py::observation_to_history_json` that
raises `PredicateReadShapeError` when a `pr` op has no matching
`predicate_reads` entry. This probe locks the behavior down both
ways:

  - Default (validate=True): missing entry raises, present entry
    (including explicit `[]`) passes.
  - Opt-out (validate=False): missing entry silently elides; the
    JSON output is identical to what the pre-R3 path would have
    emitted, so existing probes that test the silent-default path
    (`probe4.clj::probe-f3a-...`) remain valid.

Run:
  python3 scripts/h10_bridge_audit/test_predicate_reads_validation.py

Exit 0 on pass, non-zero on fail.

This file is intentionally NOT a pytest fixture (the project doesn't
have a pytest setup yet); it's a self-contained smoke-runnable script
in the spirit of the rest of `scripts/h10_bridge_audit/`.
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "src"))

from jepsen_smt.elle_bridge import (  # noqa: E402
    PredicateReadShapeError,
    observation_to_history_json,
)
from jepsen_smt.harness import Observation  # noqa: E402
from jepsen_smt.model import Op, OpKind, Skeleton, Transaction  # noqa: E402


def _mk_obs_with_pr(populate: bool) -> Observation:
    """Build a 2-tx observation: T0 writes; T1 pred-reads.

    If `populate=True`, predicate_reads gets the (1, 0) entry; if
    False, the entry is missing — exactly the typo class the R2
    finding flagged.
    """
    sk = Skeleton(
        transactions=[
            Transaction(tid=0, ops=[Op(OpKind.WRITE, key=0, value=42)]),
            Transaction(
                tid=1,
                ops=[Op(OpKind.PREDICATE_READ, predicate=("eq", "v", 42))],
            ),
        ],
        n_keys=1,
    )
    obs = Observation(skeleton=sk)
    obs.start_ns = {0: 0, 1: 2}
    obs.commit_ns = {0: 1, 1: 3}
    if populate:
        obs.predicate_reads[(1, 0)] = [(0, 42)]
    return obs


def _check(name: str, ok: bool, detail: str = "") -> None:
    marker = "PASS" if ok else "FAIL"
    print(f"  [{marker}] {name}{(' — ' + detail) if detail else ''}")
    if not ok:
        sys.exit(1)


def main() -> int:
    print("F3 validation regression probe")

    # 1. Default behavior: present pr entry passes.
    obs_ok = _mk_obs_with_pr(populate=True)
    js = observation_to_history_json(obs_ok)
    _check(
        "present (tid,op_idx) entry: default validate=True passes",
        js["predicate_reads"] == {"1/0": [[0, 42]]},
        f"got predicate_reads={js['predicate_reads']}",
    )

    # 2. Default behavior: missing pr entry RAISES.
    obs_missing = _mk_obs_with_pr(populate=False)
    raised = False
    raised_msg = ""
    try:
        observation_to_history_json(obs_missing)
    except PredicateReadShapeError as e:
        raised = True
        raised_msg = str(e)
    _check(
        "missing (tid,op_idx) entry: default validate=True raises "
        "PredicateReadShapeError",
        raised,
        raised_msg,
    )
    _check(
        "raised message names the offending (tid, op_idx)",
        "(1, 0)" in raised_msg,
        raised_msg,
    )

    # 3. Explicit empty entry [] passes (legitimate observation; not a typo).
    obs_empty = _mk_obs_with_pr(populate=False)
    obs_empty.predicate_reads[(1, 0)] = []
    js2 = observation_to_history_json(obs_empty)
    _check(
        "explicit empty `predicate_reads[(1,0)] = []` passes "
        "(legit observation, not a typo)",
        js2["predicate_reads"] == {"1/0": []},
        f"got predicate_reads={js2['predicate_reads']}",
    )

    # 4. Opt-out: validate_predicate_reads=False reproduces the silent
    #    default path used by probe4.clj's f3 probes.
    js3 = observation_to_history_json(
        obs_missing, validate_predicate_reads=False
    )
    _check(
        "validate=False with missing entry: emits empty "
        "predicate_reads (silent-default path; pre-R3 behavior)",
        js3["predicate_reads"] == {},
        f"got predicate_reads={js3['predicate_reads']}",
    )

    # 5. Opt-out doesn't suppress real entries either.
    js4 = observation_to_history_json(
        obs_ok, validate_predicate_reads=False
    )
    _check(
        "validate=False with populated entry: passes through unchanged",
        js4["predicate_reads"] == {"1/0": [[0, 42]]},
        f"got predicate_reads={js4['predicate_reads']}",
    )

    # 6a. R4: aborted-tx + missing pr entry must NOT raise (exempt).
    # See RED_TEAM_H10_BRIDGE_R3.md F3 latent regression risk: the R3
    # PostgreSQL driver's abort-skip path (harness.py) leaves
    # predicate_reads[(tid, op_idx)] unset whenever a tx aborts before
    # reaching its pr op. R3's default-True validation was treating
    # this as a typo; R4 exempts aborted txs.
    obs_aborted = _mk_obs_with_pr(populate=False)
    obs_aborted.aborted[1] = True  # T1 (which holds the pr op) aborted
    js_aborted = observation_to_history_json(obs_aborted)
    _check(
        "R4: aborted-tx + missing pr entry: validate=True exempts "
        "(no raise)",
        js_aborted["predicate_reads"] == {},
        f"got predicate_reads={js_aborted['predicate_reads']}",
    )

    # 6b. R4: NON-aborted tx + missing pr entry still raises even when
    # OTHER txs in the obs are aborted. The exemption is per-tx, not
    # global.
    sk_mixed = Skeleton(
        transactions=[
            Transaction(
                tid=0,
                ops=[Op(OpKind.PREDICATE_READ, predicate=("all",))],
            ),
            Transaction(
                tid=1,
                ops=[Op(OpKind.PREDICATE_READ, predicate=("all",))],
            ),
        ],
        n_keys=1,
    )
    obs_mixed = Observation(skeleton=sk_mixed)
    obs_mixed.start_ns = {0: 0, 1: 2}
    obs_mixed.commit_ns = {0: 1, 1: 3}
    obs_mixed.aborted[0] = True  # only T0 aborted; T1 is committed and missing
    raised_mixed = False
    raised_mixed_msg = ""
    try:
        observation_to_history_json(obs_mixed)
    except PredicateReadShapeError as e:
        raised_mixed = True
        raised_mixed_msg = str(e)
    _check(
        "R4: per-tx exemption — aborted T0 elided, committed T1 with "
        "missing pr entry still raises",
        raised_mixed and "(1, 0)" in raised_mixed_msg
        and "(0, 0)" not in raised_mixed_msg,
        raised_mixed_msg or "did not raise",
    )

    # 7. Multi-missing: all offenders are reported in the message.
    sk_multi = Skeleton(
        transactions=[
            Transaction(
                tid=0,
                ops=[
                    Op(OpKind.PREDICATE_READ, predicate=("all",)),
                    Op(OpKind.PREDICATE_READ, predicate=("eq", "v", 0)),
                ],
            ),
            Transaction(
                tid=1,
                ops=[Op(OpKind.PREDICATE_READ, predicate=("all",))],
            ),
        ],
        n_keys=1,
    )
    obs_multi = Observation(skeleton=sk_multi)
    obs_multi.start_ns = {0: 0, 1: 2}
    obs_multi.commit_ns = {0: 1, 1: 3}
    raised_multi_msg = ""
    try:
        observation_to_history_json(obs_multi)
    except PredicateReadShapeError as e:
        raised_multi_msg = str(e)
    _check(
        "multi-missing: error message reports all offending pairs",
        all(s in raised_multi_msg for s in ["(0, 0)", "(0, 1)", "(1, 0)"]),
        raised_multi_msg,
    )

    print("\nAll F3 validation checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
