# RED_TEAM_E13_ROUND9

**Date:** 2026-04-29
**Reviewer:** hostile red-team, round 9
**Verdict:** **WEAKENS_CONCLUSION** — round 9 found a real gap (Read-Your-Own-Writes
not enforced under RC), patched it, and the boundary corpus still passes 42/42.
The loop has not converged.

## TL;DR

Round 9 found a **9th bug** in 9 rounds. `check_rc` did not enforce
Read-Your-Own-Writes (RYOW) for either point-reads-of-own-overwrite or
predicate-reads-of-own-touched-keys. RC silently accepted observations
where a transaction's own preceding write/insert/delete was contradicted
by its own subsequent read — observations that SI/SER/strict-SER
correctly rejected for orthogonal reasons (no snapshot, no serial
order). The lattice ordering held (SI/SER/strict-SER never accepted
something RC rejected), but RC's "anything goes if it's just a phantom"
posture was too generous — RYOW is universal at every isolation level,
including RC.

The fix is local (62 lines added to `check_rc`) and the boundary corpus
passes 42/42 unchanged.

## Two minimal witnesses

**Witness 1 — point-read RYOW gap (now rejected):**

```python
sk = Skeleton(n_keys=1, transactions=[
    Txn([Op.w(0, 7), Op.r(0)])])         # write 7, then read own k=0
obs = Observation(reads={(0,1): 0})       # observe 0, contradicting own write
# Pre-fix:  RC accepted (treats v=0 as initial-state free pass).
# Post-fix: RC rejects with "own latest write was 7 (RYOW)".
```

**Witness 2 — predicate-read RYOW gap (now rejected):**

```python
sk = Skeleton(n_keys=1, transactions=[
    Txn([Op.insert(0, 5),
         Op(PREDICATE_READ, predicate=('eq','v',5))])])
obs = Observation(predicate_reads={(0,1): []})  # own-insert dropped from result
# Pre-fix:  RC accepted (predicate-reads under RC allow any phantom variation).
# Post-fix: RC rejects with "own write (0,5) matches predicate but row is missing (RYOW)".
```

## Root cause

`src/jepsen_smt/inference.py` `check_rc`:
- The point-read loop checked `own_v == v` to *skip* RYOW-consistent
  reads but never *rejected* `own_v != v`.
- The predicate-read loop only checked predicate-match and
  writer-existence, with a comment "phantoms are RC-permitted." This
  was over-broad: phantoms across keys the reader hasn't touched are
  RC-permitted; phantoms contradicting the reader's *own* prior writes
  are not.

## Fix

`check_rc` in `inference.py`:

1. **Point-read branch (lines 246-258):** when `own_v is not None` and
   `own_v != v`, reject with "own latest write was X (RYOW)" or
   "own-deleted key but observed value (RYOW)".

2. **Predicate-read branch (lines 322-364):** for each key the reader
   has touched (own preceding W/INSERT/DELETE), require:
   - own-deleted ⇒ key absent from result.
   - own concrete write ⇒ if key present, observed value matches own
     latest write; if key absent, the own latest write must not match
     the predicate.

   Untouched keys (initially populated or insertable) remain free to
   phantom-vary under RC.

## Verification

- 42/42 boundary cases still pass (`scripts/e13_boundary_map.py`).
- Both witnesses above are now rejected by RC; SI/SER/strict-SER
  continue to reject them on their own grounds. No SUPPORTS case was
  newly broken.
- Lattice invariant (RC ⊇ SI ⊇ SER ⊇ strict-SER) preserved:
  RC tightening cannot invert the ordering.

## Was this prophylactic or a real find?

**A real find.** Pre-fix, `check_rc` returned `True` for both
witnesses — observations that have no realizable execution because the
transaction contradicts itself. SI/SER masked the bug at the
strongest-consistency level (they each rejected for different reasons),
so it would not surface as a misclassification at the public-API level
*for these exact shapes*, but it leaves RC unsound and would surface
under any single-tx schedule where SI also accepted (e.g. trivial
single-tx phantoms over single-key own-writes). Items 7 and 8 already
showed RC unsoundness percolates upward; treating this as "harmless
because SI rejected anyway" is exactly the brittleness the lattice was
meant to avoid.

## Aggregate stance after 9 rounds

The classifier is converging in *strict* lattice order — round 7 fixed
predicate-validity universally; round 8 fixed v=0-on-insertable-key
universally; round 9 fixes RYOW universally in RC. Each round has
found a sound-direction gap, not a soundness inversion. The loop is
not done — there is no positive evidence we have exhausted the
RYOW/own-touched-key family across SI/SER/strict-SER (those branches
have their own own-write logic that I did not adversarially probe in
this round under the time budget).

## Working-tree state at end of round 9

```
M src/jepsen_smt/inference.py    (intentional RYOW fix, +62 lines)
?? .claude/                      (pre-existing, not round 9)
?? scripts/r7_*.py               (pre-existing, not round 9)
?? scripts/r8_probes.py          (pre-existing, not round 9)
```

`/tmp/r9_probe*.py` removed. No other artifacts.
