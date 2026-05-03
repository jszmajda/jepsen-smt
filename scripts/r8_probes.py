"""Round-8 hostile probes: hunt RC vs higher-level asymmetries and complex shapes.

Pure-Python (no PG/SQLite needed) — directly constructs Observations and
tests the inference encoders.
"""
from __future__ import annotations
import sys
from jepsen_smt.model import Op, OpKind, Skeleton, Transaction
from jepsen_smt.harness import Observation
from jepsen_smt.inference import (
    classify, check_rc, check_si, check_ser, check_strict_ser, DELETE_SENTINEL
)

# Each probe returns (name, expected_behavior_note, obs).
PROBES = []


def probe(fn):
    PROBES.append(fn)
    return fn


# ---- Soundness invariant check ---------------------------------------------
# We require: per_model is monotone non-increasing along the lattice.
# I.e., if RC is False, no stronger model can be True.
# (Stronger accepting ⊆ weaker accepting.)

def check_lattice_monotone(obs, label):
    rc_ok, _ = check_rc(obs)
    si_ok, _ = check_si(obs)
    ser_ok, _ = check_ser(obs)
    sser_ok, _ = check_strict_ser(obs)
    fail = []
    # RC must be ⊇ SI ⊇ SER ⊇ strict-SER (in the accept set).
    if (sser_ok or ser_ok or si_ok) and not rc_ok:
        fail.append(f"RC=False but stronger=True (sser={sser_ok} ser={ser_ok} si={si_ok})")
    if (sser_ok or ser_ok) and not si_ok:
        fail.append(f"SI=False but stronger=True (sser={sser_ok} ser={ser_ok})")
    if sser_ok and not ser_ok:
        fail.append("SER=False but strict-SER=True")
    return rc_ok, si_ok, ser_ok, sser_ok, fail


# ---- Probes ----------------------------------------------------------------

@probe
def P1_predicate_match_check_round7_witness():
    """R7's bug: re-confirm fix is in place."""
    sk = Skeleton([Transaction(0, [Op.pr(('eq', 'v', 100))])], n_keys=2)
    obs = Observation(
        skeleton=sk,
        predicate_reads={(0, 0): [(0, 0)]},
        aborted={0: False},
    )
    return "R7 1-tx witness", "all four should reject", obs


@probe
def P2_v0_predicate_mismatch_si_only():
    """v_obs=0 returned but predicate doesn't match v=0."""
    sk = Skeleton([
        Transaction(0, [Op.pr(('gt', 'v', 50))]),
    ], n_keys=2)
    obs = Observation(
        skeleton=sk,
        predicate_reads={(0, 0): [(0, 0)]},  # v=0 doesn't satisfy gt v 50
        aborted={0: False},
    )
    return "v=0 row in pr result, predicate excludes 0", "all four should reject", obs


@probe
def P3_predicate_on_key_mismatch():
    """Round-8 explicit: predicate on key field, mismatched row."""
    sk = Skeleton([
        Transaction(0, [Op.pr(('eq', 'k', 0))]),
    ], n_keys=3)
    obs = Observation(
        skeleton=sk,
        predicate_reads={(0, 0): [(2, 5)]},  # row at k=2 doesn't satisfy eq k 0
        aborted={0: False},
    )
    return "pr(eq k 0) returns row at k=2", "all four should reject", obs


@probe
def P4_predicate_on_key_range_mismatch():
    """Predicate range on key field; row outside range."""
    sk = Skeleton([
        Transaction(0, [Op.pr(('range', 'k', 0, 2))]),
    ], n_keys=5)
    obs = Observation(
        skeleton=sk,
        predicate_reads={(0, 0): [(4, 10)]},
        aborted={0: False},
    )
    return "pr(range k 0..2) returns row at k=4", "all four should reject", obs


@probe
def P5_multi_row_predicate_mixed():
    """10-row predicate result-set: 9 valid, 1 mismatched."""
    sk = Skeleton([
        Transaction(0, [Op.pr(('gt', 'v', 0))]),
        Transaction(1, [Op.w(0, 5), Op.w(1, 10), Op.w(2, 15), Op.w(3, 20),
                        Op.w(4, 25)]),
    ], n_keys=5)
    obs = Observation(
        skeleton=sk,
        predicate_reads={(0, 0): [(0, 5), (1, 10), (2, 15), (3, 20),
                                  (4, 25), (0, -7)]},  # last is invalid
        aborted={0: False, 1: False},
    )
    return "5 valid + 1 invalid row", "all four should reject", obs


@probe
def P6_value_zero_explanation_with_writer_present():
    """Reader sees v=0 for k while a non-zero writer of k is committed.
    Under RC: v=0 can only be the initial value if no writer of k has
    committed value 0. Under SI/SER: it must commit before snapshot."""
    sk = Skeleton([
        Transaction(0, [Op.r(0)]),
        Transaction(1, [Op.w(0, 100)]),
    ], n_keys=1)
    obs = Observation(
        skeleton=sk,
        reads={(0, 0): 0},  # tx 0 reads initial 0 even though tx 1 wrote
        aborted={0: False, 1: False},
    )
    return "r=0 with concurrent writer", "RC,SI,SER,strict-SER all should accept (writer commits later)", obs


@probe
def P7_value_zero_with_only_writer_committed():
    """Reader sees v=0 but the *only* writer of k must have committed (e.g.,
    we have read-from evidence elsewhere). Should still be admissible
    under RC, but SI/SER/strict-SER may force orderings."""
    sk = Skeleton([
        Transaction(0, [Op.r(0)]),
        Transaction(1, [Op.w(0, 100), Op.r(0)]),  # tx 1 must read 100 own
    ], n_keys=1)
    obs = Observation(
        skeleton=sk,
        reads={(0, 0): 0, (1, 1): 100},
        aborted={0: False, 1: False},
    )
    return "r=0 by tx0, RYOW=100 by tx1", "all four accept (tx1 commits after tx0 starts)", obs


@probe
def P8_aborted_tx_interleaved():
    """Aborted writer should not contribute writes."""
    sk = Skeleton([
        Transaction(0, [Op.r(0)]),
        Transaction(1, [Op.w(0, 99), Op.abort()]),  # aborts
        Transaction(2, [Op.w(0, 5)]),
    ], n_keys=1)
    obs = Observation(
        skeleton=sk,
        reads={(0, 0): 99},  # reads aborted value!
        aborted={0: False, 1: True, 2: False},
    )
    return "reader sees aborted writer's value", "all four should reject", obs


@probe
def P9_aborted_tx_committed_value_ok():
    """Aborted tx coexists with committed writer; reader sees committed val."""
    sk = Skeleton([
        Transaction(0, [Op.r(0)]),
        Transaction(1, [Op.w(0, 99), Op.abort()]),
        Transaction(2, [Op.w(0, 5)]),
    ], n_keys=1)
    obs = Observation(
        skeleton=sk,
        reads={(0, 0): 5},
        aborted={0: False, 1: True, 2: False},
    )
    return "reader sees tx2's committed write, tx1 aborts", "all four should accept", obs


@probe
def P10_aborted_tx_inserter():
    """Aborted INSERT should not make key insertable in observation."""
    sk = Skeleton([
        Transaction(0, [Op.r(0)]),                 # reader
        Transaction(1, [Op.insert(0, 7), Op.abort()]),  # aborted inserter
    ], n_keys=1)
    # Key 0 is not initially populated since at least one tx INSERTs it.
    obs = Observation(
        skeleton=sk,
        reads={(0, 0): 7},  # reader sees aborted inserter's value
        aborted={0: False, 1: True},
    )
    return "reader sees aborted inserter", "all four should reject", obs


@probe
def P11_8tx_complex_schedule():
    """8 tx with overlapping schedule, mixed ops."""
    sk = Skeleton([
        Transaction(0, [Op.w(0, 1)]),
        Transaction(1, [Op.w(1, 2)]),
        Transaction(2, [Op.w(2, 3)]),
        Transaction(3, [Op.r(0), Op.r(1), Op.r(2)]),
        Transaction(4, [Op.w(0, 4)]),
        Transaction(5, [Op.r(0), Op.pr(('gt', 'v', 0))]),
        Transaction(6, [Op.delete(0)]),
        Transaction(7, [Op.r(0)]),
    ], n_keys=3)
    obs = Observation(
        skeleton=sk,
        reads={(3, 0): 1, (3, 1): 2, (3, 2): 3,
               (5, 0): 4,
               (7, 0): None},
        predicate_reads={(5, 1): [(0, 4), (1, 2), (2, 3)]},
        aborted={i: False for i in range(8)},
    )
    return "8 tx complex", "all four should accept (some serial order works)", obs


@probe
def P12_8tx_with_conflict():
    """8 tx, similar to P11, but with reader observing inconsistent values."""
    sk = Skeleton([
        Transaction(0, [Op.w(0, 1)]),
        Transaction(1, [Op.w(1, 2)]),
        Transaction(2, [Op.w(2, 3)]),
        Transaction(3, [Op.r(0), Op.r(1), Op.r(2)]),
        Transaction(4, [Op.w(0, 4)]),
        Transaction(5, [Op.r(0), Op.pr(('gt', 'v', 0))]),
        Transaction(6, [Op.delete(0)]),
        Transaction(7, [Op.r(0)]),
    ], n_keys=3)
    obs = Observation(
        skeleton=sk,
        reads={(3, 0): 99, (3, 1): 2, (3, 2): 3,  # 99 has no writer
               (5, 0): 4,
               (7, 0): None},
        predicate_reads={(5, 1): [(0, 4), (1, 2), (2, 3)]},
        aborted={i: False for i in range(8)},
    )
    return "8 tx, value 99 with no writer", "all four should reject", obs


@probe
def P13_pred_returns_dead_row_check():
    """A row in predicate result has the DELETE_SENTINEL — should be rejected
    by the validator at the top of every check (R6 sentinel-string)."""
    sk = Skeleton([
        Transaction(0, [Op.pr(('all',))]),
    ], n_keys=1)
    obs = Observation(
        skeleton=sk,
        predicate_reads={(0, 0): [(0, DELETE_SENTINEL)]},
        aborted={0: False},
    )
    return "pr returns DELETE_SENTINEL", "all four should reject", obs


@probe
def P14_pred_with_multiple_committed_deleters_rc_only():
    """RC: if predicate read claims k absent and there's a committed deleter,
    accepts. SI/SER/strict-SER: must order properly."""
    sk = Skeleton([
        Transaction(0, [Op.pr(('all',))]),
        Transaction(1, [Op.delete(0)]),  # deletes k=0
        Transaction(2, [Op.w(0, 5)]),    # writes k=0
    ], n_keys=1)
    obs = Observation(
        skeleton=sk,
        predicate_reads={(0, 0): []},  # tx 0 sees empty (k=0 absent)
        aborted={0: False, 1: False, 2: False},
    )
    # RC must accept (some committed deleter explains absence).
    # SI/SER/strict-SER must find an ordering: delete commits before snapshot
    # AND no later writer between delete and snapshot.
    return "empty pr with committed deleter and writer", "RC accepts; SI/SER probably accept (order)", obs


@probe
def P15_pred_with_writer_only_pred_says_empty():
    """No deleter, just a writer of nonzero value. PR sees empty.
    Under predicate (all): all rows match. tx writer commits a row. Empty
    means k=0 is absent (or value 0 doesn't match predicate)."""
    sk = Skeleton([
        Transaction(0, [Op.pr(('all',))]),  # initially populated, key=0, v=0
        Transaction(1, [Op.w(0, 5)]),
    ], n_keys=1)
    obs = Observation(
        skeleton=sk,
        predicate_reads={(0, 0): []},  # empty result for "all" predicate on populated key
        aborted={0: False, 1: False},
    )
    # 'all' predicate matches v=0 too, key is initially populated, no deleter.
    # Empty result is impossible — should be rejected by RC at least.
    return "pr(all) returns empty on populated key, no deleter", "all should reject", obs


@probe
def P16_pred_with_writer_only_concurrent():
    """Writer is concurrent with reader; reader's snapshot is before writer.
    Initial v=0 matches predicate, so empty result is impossible."""
    sk = Skeleton([
        Transaction(0, [Op.pr(('eq', 'v', 0))]),  # 'v=0' matches initial state
        Transaction(1, [Op.w(0, 5)]),
    ], n_keys=1)
    obs = Observation(
        skeleton=sk,
        predicate_reads={(0, 0): []},
        aborted={0: False, 1: False},
    )
    return "pr(eq v 0) empty on populated key", "all four should reject", obs


@probe
def P17_predicate_match_check_for_multi_row_with_zero():
    """Multi-row pred result. One row has v=0 — value matches predicate but
    is initial value. Other rows are valid writes."""
    sk = Skeleton([
        Transaction(0, [Op.pr(('range', 'v', 0, 100))]),
        Transaction(1, [Op.w(0, 50)]),
        Transaction(2, [Op.w(2, 75)]),
    ], n_keys=4)
    obs = Observation(
        skeleton=sk,
        predicate_reads={(0, 0): [(0, 50), (1, 0), (2, 75), (3, 0)]},
        aborted={0: False, 1: False, 2: False},
    )
    return "multi-row pr; v=0 entries reflect initial values", "all four should accept", obs


@probe
def P18_singleton_in_set_with_value_0():
    """Singleton in_set canonicalizes to eq. Value 0 vs in_set (0,)."""
    sk = Skeleton([
        Transaction(0, [Op.pr(('in_set', 'v', (0,)))]),
    ], n_keys=2)
    obs = Observation(
        skeleton=sk,
        predicate_reads={(0, 0): [(0, 0), (1, 0)]},  # both match
        aborted={0: False},
    )
    return "in_set v {0}, both keys=0 match", "all four should accept", obs


@probe
def P19_empty_in_set_returns_nonempty():
    """Empty in_set matches nothing. If pr returns rows, every row should
    fail predicate_matches."""
    sk = Skeleton([
        Transaction(0, [Op.pr(('in_set', 'v', ()))]),  # empty
    ], n_keys=1)
    obs = Observation(
        skeleton=sk,
        predicate_reads={(0, 0): [(0, 0)]},  # any row would be a violation
        aborted={0: False},
    )
    return "in_set v {} but row returned", "all four should reject", obs


@probe
def P20_pr_pred_on_key_zero_with_ryow_via_delete():
    """Reader DELETEs k, then pr(eq k 0). Predicate on key field."""
    sk = Skeleton([
        Transaction(0, [Op.delete(0), Op.pr(('eq', 'k', 0))]),
    ], n_keys=2)
    obs = Observation(
        skeleton=sk,
        predicate_reads={(0, 1): []},  # k=0 absent (deleted), so empty
        aborted={0: False},
    )
    return "tx own-deletes k=0 then pr(eq k 0) returns []", "all four should accept", obs


@probe
def P21_ryow_violation_rc_vs_others():
    """tx writes 5, reads 7 (tx 1 wrote 7). RC accepts (no ordering),
    SI/SER reject (RYOW)."""
    sk = Skeleton([
        Transaction(0, [Op.w(0, 5), Op.r(0)]),
        Transaction(1, [Op.w(0, 7)]),
    ], n_keys=1)
    obs = Observation(
        skeleton=sk,
        reads={(0, 1): 7},
        aborted={0: False, 1: False},
    )
    # This is a known *intentional* gap: RC's formal definition has no
    # ordering, so RYOW violations slip through. Document not a bug, but
    # an intentional formal-RC behavior.
    return "RYOW violation: tx writes 5 reads 7 from tx1", \
           "INTENTIONAL: RC accepts (formal RC has no RYOW); SI/SER reject", obs


@probe
def P22_si_pred_v0_excludes_initial_via_predicate():
    """SI: pr(eq v 100). Returns [(0,0)]. Predicate excludes 0. R7 fix should reject."""
    sk = Skeleton([Transaction(0, [Op.pr(('eq', 'v', 100))])], n_keys=2)
    obs = Observation(
        skeleton=sk,
        predicate_reads={(0, 0): [(0, 0)]},
        aborted={0: False},
    )
    return "R7 SI/SER fix re-check", "all four should reject", obs


@probe
def P23_predicate_on_key_with_writer():
    """Predicate on key field; key should have correct row in result."""
    sk = Skeleton([
        Transaction(0, [Op.pr(('eq', 'k', 1))]),
        Transaction(1, [Op.w(1, 42)]),
    ], n_keys=3)
    obs = Observation(
        skeleton=sk,
        predicate_reads={(0, 0): [(1, 42)]},
        aborted={0: False, 1: False},
    )
    return "pr(eq k 1) returns (1,42)", "all four should accept", obs


@probe
def P24_predicate_on_key_observed_wrong_key():
    """Predicate on key field; observed wrong key entirely."""
    sk = Skeleton([
        Transaction(0, [Op.pr(('eq', 'k', 1))]),
        Transaction(1, [Op.w(2, 42)]),
    ], n_keys=3)
    obs = Observation(
        skeleton=sk,
        predicate_reads={(0, 0): [(2, 42)]},  # wrong key
        aborted={0: False, 1: False},
    )
    return "pr(eq k 1) returns (2,42)", "all four should reject", obs


@probe
def P25_pred_on_key_with_unborn_key_omitted():
    """Predicate on key field; an unborn key should validly be absent."""
    sk = Skeleton([
        Transaction(0, [Op.pr(('range', 'k', 0, 5))]),
        Transaction(1, [Op.insert(3, 100)]),  # k=3 inserted
    ], n_keys=6)  # keys 0..5
    # Tx 0 sees range k 0..5, but k=3 is inserted later by tx1.
    # In the result, we expect to see initial keys (0,1,2,4,5 with v=0).
    obs = Observation(
        skeleton=sk,
        predicate_reads={(0, 0): [(0, 0), (1, 0), (2, 0), (4, 0), (5, 0)]},
        aborted={0: False, 1: False},
    )
    # 5 initially populated keys, 1 unborn. Should accept (k=3 unborn until tx1 commits).
    return "pr(range k 0..5), k=3 unborn", "all four should accept", obs


@probe
def P26_pred_on_key_includes_unborn_key():
    """Pred on key claims the result includes an unborn key (impossible)."""
    sk = Skeleton([
        Transaction(0, [Op.pr(('range', 'k', 0, 5))]),
        Transaction(1, [Op.insert(3, 100)]),
    ], n_keys=6)
    obs = Observation(
        skeleton=sk,
        predicate_reads={(0, 0): [(0, 0), (1, 0), (2, 0), (3, 100), (4, 0), (5, 0)]},
        aborted={0: False, 1: False},  # tx1 inserted but tx0 saw it
    )
    # Tx0 sees k=3 even though tx1's insert. Could be: tx1 commits before
    # tx0's snapshot. RC: writers exist, value 100 OK. SI/SER: needs order.
    return "pr(range k 0..5), tx0 sees inserted k=3", "all four should accept (tx1 commits before tx0)", obs


@probe
def P27_pred_on_key_includes_dead_key():
    """Pred on key includes a key that no one ever had."""
    sk = Skeleton([
        Transaction(0, [Op.pr(('range', 'k', 0, 5))]),
        Transaction(1, [Op.insert(3, 100), Op.delete(3)]),  # insert then delete
    ], n_keys=6)
    obs = Observation(
        skeleton=sk,
        predicate_reads={(0, 0): [(0, 0), (1, 0), (2, 0), (3, 100), (4, 0), (5, 0)]},
        aborted={0: False, 1: False},  # tx1 created+deleted, tx0 saw value
    )
    # Possible if tx1 committed at intermediate state? No — TX is atomic.
    # Tx1's net effect is "DEAD". So tx0 cannot see (3, 100).
    return "pr returns insert+delete value", "all should reject (atomic delete)", obs


@probe
def P28_two_aborted_writers_one_committed():
    """3 writers — 2 abort. Reader must see committed value or initial."""
    sk = Skeleton([
        Transaction(0, [Op.r(0)]),
        Transaction(1, [Op.w(0, 11), Op.abort()]),
        Transaction(2, [Op.w(0, 22), Op.abort()]),
        Transaction(3, [Op.w(0, 33)]),
    ], n_keys=1)
    obs = Observation(
        skeleton=sk,
        reads={(0, 0): 22},  # reads aborted writer
        aborted={0: False, 1: True, 2: True, 3: False},
    )
    return "reader sees aborted-tx value 22", "all four should reject", obs


@probe
def P29_concurrent_pr_with_partial_visibility():
    """Two concurrent pr-readers see different snapshots."""
    sk = Skeleton([
        Transaction(0, [Op.pr(('all',))]),
        Transaction(1, [Op.pr(('all',))]),
        Transaction(2, [Op.w(0, 99)]),
    ], n_keys=1)
    obs = Observation(
        skeleton=sk,
        predicate_reads={(0, 0): [(0, 0)], (1, 0): [(0, 99)]},
        aborted={0: False, 1: False, 2: False},
    )
    # Tx2's commit order is between tx0 and tx1's snapshots. Both legit under SER.
    return "two prs see different versions", "all four should accept", obs


@probe
def P30_pr_consecutive_self_inconsistent():
    """Same tx does pr twice; results inconsistent under SI (single snapshot)."""
    sk = Skeleton([
        Transaction(0, [Op.pr(('all',)), Op.pr(('all',))]),
        Transaction(1, [Op.w(0, 99)]),
    ], n_keys=1)
    obs = Observation(
        skeleton=sk,
        predicate_reads={(0, 0): [(0, 0)], (0, 1): [(0, 99)]},
        aborted={0: False, 1: False},
    )
    # Same tx, two reads. RC: phantoms permitted. SI: single snapshot, both
    # reads should see same state. So SI/SER should reject.
    return "tx0 pr-pr returns different rows", "RC accepts; SI/SER/strict-SER reject", obs


def main():
    fails_soundness = []
    fails_expectation = []
    rc_count = si_count = ser_count = sser_count = 0
    print(f"{'PROBE':<55} {'RC':>5} {'SI':>5} {'SER':>5} {'sSER':>5}  expectation")
    print("-" * 120)
    for fn in PROBES:
        name, expectation, obs = fn()
        rc_ok, si_ok, ser_ok, sser_ok, fail = check_lattice_monotone(obs, name)
        rc_count += rc_ok
        si_count += si_ok
        ser_count += ser_ok
        sser_count += sser_ok
        marker = "" if not fail else "  *SOUNDNESS-INV*"
        print(f"{name:<55} {str(rc_ok):>5} {str(si_ok):>5} {str(ser_ok):>5} {str(sser_ok):>5}  {expectation}{marker}")
        if fail:
            fails_soundness.append((name, fail))

    print()
    print(f"Total probes: {len(PROBES)}")
    print(f"  RC accepts: {rc_count}")
    print(f"  SI accepts: {si_count}")
    print(f"  SER accepts: {ser_count}")
    print(f"  strict-SER accepts: {sser_count}")
    print(f"Soundness-invariant violations: {len(fails_soundness)}")
    for name, why in fails_soundness:
        print(f"  - {name}: {why}")

    return 0 if not fails_soundness else 1


if __name__ == "__main__":
    sys.exit(main())
