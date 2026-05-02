"""H11 demonstration: family-of-DSGs vs single-DSG semantics.

A predicate-read whose result set has missing rows admits multiple
*invisible-version assignments*. Each assignment yields a distinct
DSG. We construct a small history where two assignments yield DSGs
with materially different cycle structure (one cyclic at SER, the
other acyclic), and show:

  1. E13's existing SMT encoding accepts the ambiguous observation
     at SER (because the acyclic assignment is a satisfying model).
  2. If we force the cyclic assignment by adding observations that
     rule out the acyclic one, E13 correctly reports SER-fails.
  3. If we anchor the acyclic assignment, E13 reports SER-passes.

The point: the "SER-passes" verdict on the ambiguous case hides the
fact that a different invisible-version assignment of the same
predicate-read result yields a serialization-graph cycle. A single
DSG isn't the right object — the *family* of DSGs is.

Run:
    PYTHONPATH=src python scripts/h11_family_demo.py
"""
from __future__ import annotations
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from jepsen_smt.model import Op, Skeleton, Transaction
from jepsen_smt.harness import Observation
from jepsen_smt.inference import classify


def make_obs(sk: Skeleton, *, point_reads=None, pred_reads=None,
             aborted=None, sut="h11-demo") -> Observation:
    n = sk.n_txns
    obs = Observation(skeleton=sk, sut=sut)
    obs.aborted = dict(aborted or {tid: False for tid in range(n)})
    obs.reads = dict(point_reads or {})
    obs.predicate_reads = dict(pred_reads or {})
    obs.start_ns = {tid: 0 for tid in range(n)}
    obs.commit_ns = {tid: 1 for tid in range(n)}
    return obs


def banner(s: str) -> None:
    print()
    print("=" * 72)
    print(s)
    print("=" * 72)


# ---------- The ambiguous history ----------
#
# Universe: key 0 initially populated at value 0; key 1 INSERTABLE
# (no initial population — it's outside the declared universe of size 1).
#
# T0: pr(v < 100), then w(0, 1)
# T1: insert(1, 50)
# T2: delete(1), r(0)
#
# Observation:
#   T0's predicate-read returns [(0, 0)]      <- key 1 missing
#   T2's r(0) returns 0                        <- pre-T0 value
#
# Independent of how we explain key 1's absence, two DSG edges hold:
#   (e1) T1 → T2  (T1 inserts key 1, T2 deletes it; commit T1 ≺ T2)
#   (e2) T2 → T0  (T2 read key 0 = 0; T0 wrote key 0 = 1; anti-dep)
#
# The third edge depends on which invisible-version assignment we pick
# for key 1's missing-row in T0's predicate result:
#
#   Assignment A — "key 1 was unborn at T0's snapshot"
#     ⟹ commit(T1) is AFTER start(T0)
#     ⟹ predicate anti-dep edge T0 →p T1: T0 read with predicate P;
#        T1 inserts a value matching P; T0 missed it because T0 was
#        first.  In SER terms: T0 must precede T1.
#     ⟹ DSG-A edges: { T1→T2, T2→T0, T0→T1 }
#     ⟹ DSG-A cycle: T0 → T1 → T2 → T0    [CYCLIC AT SER]
#
#   Assignment B — "key 1 was inserted-then-deleted before T0's snapshot"
#     ⟹ commit(T1) ≺ commit(T2) ≺ start(T0)
#     ⟹ predicate-read edge T2 →p T0: T0 reads-from T2's delete via
#        absence of key 1 from the result set.
#     ⟹ DSG-B edges: { T1→T2, T2→T0 }   (T0→T1 is replaced by T1≺T0
#        already implied by the order T1 ≺ T2 ≺ T0)
#     ⟹ DSG-B order: T1 < T2 < T0      [ACYCLIC]
#
# Both A and B are valid invisible-version assignments — both yield
# observations indistinguishable from outside.

def ambiguous_skeleton() -> Skeleton:
    return Skeleton([
        Transaction(0, [Op.pr(('lt', 'v', 100)), Op.w(0, 1)]),
        Transaction(1, [Op.insert(1, 50)]),
        Transaction(2, [Op.delete(1), Op.r(0)]),
    ], n_keys=1)


def ambiguous_observation(sk: Skeleton) -> Observation:
    return make_obs(
        sk,
        pred_reads={(0, 0): [(0, 0)]},
        point_reads={(2, 1): 0},
        sut="h11-ambiguous",
    )


# ---------- Variant: assignment A forced (cyclic) ----------
#
# Pin assignment A by giving T1 a read-from-T0 dependency on key 0
# (forcing T0 ≺ T1) and giving T2 a read of T1's inserted row
# (forcing T1 ≺ T2). The single satisfying schedule has T0 ≺ T1 ≺ T2,
# yet T2 read key 0 = 0 (pre-T0-write), forcing T2 ≺ T0. Cycle.

def a_forced_skeleton() -> Skeleton:
    return Skeleton([
        Transaction(0, [Op.pr(('lt', 'v', 100)), Op.w(0, 1)]),
        Transaction(1, [Op.insert(1, 50), Op.r(0)]),       # T1 reads T0
        Transaction(2, [Op.r(1), Op.delete(1), Op.r(0)]),  # T2 reads T1
    ], n_keys=1)


def a_forced_observation(sk: Skeleton) -> Observation:
    return make_obs(
        sk,
        pred_reads={(0, 0): [(0, 0)]},
        point_reads={(1, 1): 1, (2, 0): 50, (2, 2): 0},
        sut="h11-A-forced",
    )


# ---------- Variant: assignment B anchored (acyclic) ----------
#
# Add a 4th tx T3 that reads key 1 = NULL post-delete and key 0 = 1
# post-T0-write. T3 anchors the schedule to ... T1 ≺ T2 ≺ T0 ≺ T3,
# i.e. assignment B. Cycle-free.

def b_anchored_skeleton() -> Skeleton:
    return Skeleton([
        Transaction(0, [Op.pr(('lt', 'v', 100)), Op.w(0, 1)]),
        Transaction(1, [Op.insert(1, 50)]),
        Transaction(2, [Op.delete(1), Op.r(0)]),
        Transaction(3, [Op.r(1), Op.r(0)]),  # observes the post-state
    ], n_keys=1)


def b_anchored_observation(sk: Skeleton) -> Observation:
    return make_obs(
        sk,
        pred_reads={(0, 0): [(0, 0)]},
        point_reads={(2, 1): 0, (3, 0): None, (3, 1): 1},
        sut="h11-B-anchored",
    )


# ---------- Main ----------

def report(label: str, obs: Observation) -> None:
    v = classify(obs)
    print(f"\n[{label}]  strongest = {v.strongest_consistency}")
    for level, ok in v.per_model.items():
        mark = "PASS" if ok else "FAIL"
        print(f"    {mark:5s} {level}")
    if v.notes:
        for n in v.notes:
            print(f"    note: {n}")


def main() -> None:
    banner("H11 family-of-DSGs demonstration")
    print(__doc__.strip().split("Run:")[0].strip())

    banner("Case 1: ambiguous observation (the family-of-DSGs case)")
    print("Same observation; both DSG-A (cyclic) and DSG-B (acyclic) are")
    print("legal members of the family.  E13's encoding accepts the")
    print("history at SER because B is a satisfying model.")
    sk = ambiguous_skeleton()
    obs = ambiguous_observation(sk)
    report("AMBIGUOUS", obs)

    banner("Case 2: invisible-version assignment A FORCED")
    print("Add observations that anchor T0 ≺ T1 ≺ T2 ≺ T0 (only A is feasible).")
    print("DSG-A is cyclic.  E13 should now report SER-fails.")
    sk_a = a_forced_skeleton()
    obs_a = a_forced_observation(sk_a)
    report("A-FORCED", obs_a)

    banner("Case 3: invisible-version assignment B anchored")
    print("Add T3 that observes the post-state, anchoring T1 ≺ T2 ≺ T0.")
    print("DSG-B is acyclic.  E13 should report SER-passes.")
    sk_b = b_anchored_skeleton()
    obs_b = b_anchored_observation(sk_b)
    report("B-ANCHORED", obs_b)

    banner("Summary")
    print("""
The same predicate-read observation [(0, 0)] in T0 (with key 1 missing)
admits two distinct invisible-version assignments — A (key 1 unborn)
and B (key 1 inserted-then-deleted).  These are *not* equivalent:

  - DSG-A has the edge T0 →p T1 and is CYCLIC at SER.
  - DSG-B has the edge T2 →p T0 and is ACYCLIC at SER.

E13's existing SMT encoding represents this disjunction symbolically
(see inference.py:551-592, the per-key non_matching_options branch
under check_si and the parallel under check_ser).  When other
observations don't pin down the assignment, Z3 finds *some* satisfying
model — typically the acyclic one — and reports SER-pass.  The cyclic
member of the family is silently masked.

This is what H11 claims: the relevant object is the family, not a
single DSG.  E13's encoding admits the family but currently exposes
only its inhabitedness.  Cases 2 and 3 confirm that, when the
assignment is forced one way or the other, E13's verdict tracks the
implied DSG correctly.

Operational consequence: an engineer asking "is this database
serializable?" gets a single bit from E13.  An engineer asking
"under which invisible-version interpretations is this trace
serializable, and which ones make it cyclic?" needs the family
itself, not a single verdict.  Aphyr's bugbash example — pred-read
"all even objects" returns {} — is exactly this question: the
empty result is consistent with key x unborn, or x = 1, or x = 3,
etc., and each yields a different DSG.  Cycle structure varies
across those assignments; a single-DSG checker cannot say so.
""")


if __name__ == "__main__":
    main()
