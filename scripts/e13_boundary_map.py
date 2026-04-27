"""E13 boundary mapping: 10+ small synthesized cases probing where E13
and the two Elle checkers (rw-register + closed-predicate) agree and
diverge. Each case is hand-built so we know the textbook answer.

The matrix tells us:
- Where all three agree (the easy cases)
- Where E13 alone gives a verdict (untranslatable predicates)
- Where E13 + closed-predicate agree but rw-register doesn't
- Where E13 disagrees with closed-predicate (the boundary)
"""
from __future__ import annotations
import sys
from dataclasses import dataclass

from jepsen_smt.model import Op, Skeleton, Transaction
from jepsen_smt.harness import Observation
from jepsen_smt.elle_bridge import classify_batch as elle_batch
from jepsen_smt.inference import classify as e13_classify


@dataclass
class Case:
    name: str
    expected: str  # textbook strongest consistent model
    skeleton: Skeleton
    observation: Observation


def make_obs(sk: Skeleton, *, point_reads=None, pred_reads=None,
             aborted=None, start_ns=None, commit_ns=None,
             final_state=None) -> Observation:
    obs = Observation(skeleton=sk, sut="boundary")
    n = sk.n_txns
    obs.aborted = dict(aborted or {tid: False for tid in range(n)})
    if point_reads:
        for k, v in point_reads.items():
            obs.reads[k] = v
    if pred_reads:
        for k, rows in pred_reads.items():
            obs.predicate_reads[k] = rows
    obs.start_ns = dict(start_ns or {tid: tid * 2 for tid in range(n)})
    obs.commit_ns = dict(commit_ns or {tid: tid * 2 + 1 for tid in range(n)})
    if final_state:
        obs.final_state = dict(final_state)
    return obs


def case(name: str, expected: str, sk: Skeleton, **kw) -> Case:
    return Case(name=name, expected=expected,
                skeleton=sk, observation=make_obs(sk, **kw))


# ------- Cases -------

CASES: list[Case] = []

# 1. Membership-change phantom under (eq,v,0): key 0 leaves match set
sk = Skeleton([
    Transaction(0, [Op.pr(('eq','v',0)), Op.pr(('eq','v',0))]),
    Transaction(1, [Op.w(0, 100)]),
], n_keys=2)
CASES.append(case("membership-phantom (eq)", "read-committed", sk,
                  pred_reads={(0,0):[(0,0),(1,0)], (0,1):[(1,0)]}))

# 2. Value-change phantom under (all,): key 0 value changes 0->100
sk = Skeleton([
    Transaction(0, [Op.pr(('all',)), Op.pr(('all',))]),
    Transaction(1, [Op.w(0, 100)]),
], n_keys=2)
CASES.append(case("value-phantom (all)", "read-committed", sk,
                  pred_reads={(0,0):[(0,0),(1,0)], (0,1):[(0,100),(1,0)]}))

# 3. Untranslatable: phantom under (neq,v,0)
sk = Skeleton([
    Transaction(0, [Op.pr(('neq','v',0)), Op.pr(('neq','v',0))]),
    Transaction(1, [Op.w(0, 100)]),
], n_keys=1)
CASES.append(case("phantom (neq)", "read-committed", sk,
                  pred_reads={(0,0):[], (0,1):[(0,100)]}))

# 4. Read-your-own-writes: tx writes then predicate-reads, sees own write
sk = Skeleton([
    Transaction(0, [Op.w(0, 100), Op.pr(('neq','v',0))]),
], n_keys=1)
CASES.append(case("RYOW predicate", "strict-serializable", sk,
                  pred_reads={(0,1):[(0,100)]}, final_state={0:100}))

# 5. Read-only: tx does only predicate reads, no writes
sk = Skeleton([
    Transaction(0, [Op.pr(('all',))]),
    Transaction(1, [Op.pr(('all',))]),
], n_keys=2)
CASES.append(case("read-only predicates", "strict-serializable", sk,
                  pred_reads={(0,0):[(0,0),(1,0)], (1,0):[(0,0),(1,0)]}))

# 6. Different predicates, different sets in same tx (LEGAL — not a phantom)
sk = Skeleton([
    Transaction(0, [Op.pr(('eq','v',0)), Op.pr(('eq','v',100))]),
    Transaction(1, []),  # placeholder
], n_keys=2)
sk.transactions[1].ops = [Op.r(0)]
CASES.append(case("different-predicates same-tx", "strict-serializable", sk,
                  pred_reads={(0,0):[(0,0),(1,0)], (0,1):[]},
                  point_reads={(1,0): 0}))

# 7. Phantom with two readers (T0, T2) both seeing change after T1's write
sk = Skeleton([
    Transaction(0, [Op.pr(('eq','v',0)), Op.pr(('eq','v',0))]),
    Transaction(1, [Op.w(0, 100)]),
    Transaction(2, [Op.pr(('eq','v',0)), Op.pr(('eq','v',0))]),
], n_keys=2)
# T0 sees both initial; T1 commits; T2 sees both initial first, then key 0 missing
CASES.append(case("multi-tx phantom (T2 sees change too)", "read-committed", sk,
                  pred_reads={(0,0):[(0,0),(1,0)], (0,1):[(1,0)],
                              (2,0):[(0,0),(1,0)], (2,1):[(1,0)]}))

# 8. Mixed point + predicate consistent within a tx
sk = Skeleton([
    Transaction(0, [Op.r(0), Op.pr(('eq','v',0))]),
    Transaction(1, [Op.w(0, 100)]),
], n_keys=2)
CASES.append(case("mixed point+predicate (consistent)", "strict-serializable", sk,
                  point_reads={(0,0): 0},
                  pred_reads={(0,1):[(0,0),(1,0)]}))

# 9. Mixed point + predicate where T0's point read and predicate read of
#    key 0 disagree on its value. Under SI this is forbidden (single
#    snapshot per tx), but under RC each read sees the state at its time.
sk = Skeleton([
    Transaction(0, [Op.r(0), Op.pr(('eq','v',100))]),
    Transaction(1, [Op.w(0, 100)]),
], n_keys=2)
CASES.append(case("mixed point+predicate (RC-only)", "read-committed", sk,
                  point_reads={(0,0): 0},
                  pred_reads={(0,1):[(0,100)]}))

# 10. Aborted predicate reader (predicate read in aborted tx — should be ignored)
sk = Skeleton([
    Transaction(0, [Op.pr(('all',)), Op.abort()]),
    Transaction(1, [Op.w(0, 100)]),
], n_keys=2)
CASES.append(case("aborted predicate reader", "strict-serializable", sk,
                  pred_reads={(0,0):[(0,0),(1,0)]},
                  aborted={0: True, 1: False}))

# 11. Predicate-only read where everything matches initial
sk = Skeleton([
    Transaction(0, [Op.pr(('lt','v',1000))]),
], n_keys=3)
CASES.append(case("trivially-true range read", "strict-serializable", sk,
                  pred_reads={(0,0):[(0,0),(1,0),(2,0)]}))

# 12. Predicate read returns empty when nothing matches (correct behavior)
sk = Skeleton([
    Transaction(0, [Op.pr(('gt','v',999))]),
], n_keys=3)
CASES.append(case("empty match-set", "strict-serializable", sk,
                  pred_reads={(0,0):[]}))


def normalize(s):
    if s is None: return "(none)"
    if s in ("strict-serializable", "serializable"): return "ser-band"
    if s == "snapshot-isolation": return "si"
    if s == "read-committed": return "rc"
    return s


def main():
    print(f"Running {len(CASES)} boundary cases through both classifiers (one JVM startup)...")
    e13_verdicts = [e13_classify(c.observation) for c in CASES]
    elle_verdicts = elle_batch([c.observation for c in CASES], timeout_s=300.0)

    print(f"\n{'case':45s}  {'expected':10s}  {'E13':10s}  {'rw-reg':10s}  {'cp':14s}")
    print("-" * 110)
    bad = []
    for c, e13, elle in zip(CASES, e13_verdicts, elle_verdicts):
        e13_n = normalize(e13.strongest_consistency)
        rw_n = normalize(elle.strongest_consistency)
        cp_n = ("unsupported" if not elle.closed_predicate_supported
                else normalize(elle.closed_predicate_strongest))
        exp_n = normalize(c.expected) if c.expected != "(none)" else "(none)"
        e13_ok = "OK" if e13_n == exp_n else "DIFF"
        cp_ok = ("?" if cp_n == "unsupported"
                 else "OK" if cp_n == exp_n else "DIFF")
        print(f"  {c.name:43s}  {exp_n:10s}  "
              f"{e13_n:7s}{e13_ok:5s}  {rw_n:10s}  {cp_n:12s}{cp_ok:5s}")
        if e13_n != exp_n:
            bad.append((c, e13))

    if bad:
        print("\nE13 verdicts that don't match textbook:")
        for c, e13 in bad:
            print(f"  {c.name}: expected={c.expected} got={e13.strongest_consistency}")
            for n in e13.notes[:3]:
                print(f"    note: {n}")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
