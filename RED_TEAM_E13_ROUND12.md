# RED_TEAM_E13_ROUND12

**Date:** 2026-04-27
**Reviewer:** hostile red-team, round 12
**Verdict:** **WEAKENS_CONCLUSION** — the lattice-monotonicity property
test holds at 20000 cases (0 inversions; mutation-test confirms it has
detection power), so the R7→R11 family is genuinely retired. **But** I
found a new, *non-lattice-monotone* bug of a different shape that the
property test is structurally blind to: an OOR cross-tx INSERT phantom
that the reader did not observe is invisible to all four encoders'
predicate-read per-key loops. This inflates SI/SER/strict-SER (and even
RC, weakly) on adversarial input. Boundary corpus still 46/46 because
no boundary case exercises this exact shape.

## TL;DR

Round 11 unified the predicate-read per-key iteration domain to
`range(n_keys) | observed_by_key | own_touched`. **It did not include
cross-tx writes / inserts / deletes.** When another committed tx
INSERTs an OOR key whose row should be visible to a strict-SER reader
under real-time ordering (or to an SI/SER reader chained via read-from
edges), the per-key loop never iterates that key, so the
"key-not-in-result-but-its-only-reachable-value-matches-predicate"
check is unreachable.

Two minimal witnesses (compare in-range vs OOR, all else identical):

```python
# V1 (OOR k=5, n_keys=1): tx0 commits at 50ns, tx1 starts at 100ns,
#                         tx1 pr(eq,v,100) result=[]
# Expected: rc=T si=T ser=T sser=F (real-time forces tx0<tx1 in serial,
#           tx1 must see (5,100), result missing it ⇒ strict-SER violation)
# Actual:   rc=T si=T ser=T sser=T   <-- BUG: silently inflates strict-SER

# V2 (k=0, n_keys=1, otherwise identical): rc=T si=T ser=T sser=F  (correct)

# A (read-from chain on OOR insert):
# tx0 insert(5,100); tx1 r(5)=100 + w(0,1); tx2 r(0)=1 + pr(eq,v,100)=[]
# Expected: rc=T si=F ser=F sser=F (chain forces tx0<tx1<tx2 serial; tx2
#           must see (5,100); missing ⇒ SI/SER violation, not just sSER)
# Actual:   rc=T si=T ser=T sser=T   <-- BUG: inflates all three

# B (k=0 in-range, otherwise identical): rc=T si=F ser=F sser=F  (correct)
```

Both inflations are silent: lattice monotone (`rc≥si≥ser≥sser` holds in
all four cases) but the wrong verdict against ground truth.

## Why the lattice property test misses it

The lattice property test asserts
`accept(s-ser) ⊆ accept(ser) ⊆ accept(si) ⊆ accept(rc)`. The bug
preserves this inclusion exactly: it falsely accepts uniformly across
the lattice. The property test only catches cases where one model
accepts and a *strictly weaker* model rejects (R7-R11 archetype). It
cannot catch a uniform inflation.

I verified this empirically: 20000-case property-test run (`-n 1000
--seeds 1..20`) at 0 inversions while this bug was present. Strong
*coverage* signal for the R7-R11 family; **does not generalize** to
non-monotone-violating bugs.

## Round 11 fix is real and complete for its scope

I mutation-tested by reverting the R11 structural fix on `check_si`
only. The property test caught it: 3/2500 inversions (seed 1 i=254,
seed 4 i=2, seed 5 i=451). The property test has detection power for
the family it was designed for. Mutation reverted; tree clean.

I also confirmed no other R7-R11-archetype bug survived: 400-case
extreme adversarial fuzz (5-12 tx, 5-15 ops/tx, huge `in_set`
predicates with 200 elements, INT_MIN/INT_MAX values, 40% OOR keys) —
0 lattice inversions.

## Code locations of the new gap

`src/jepsen_smt/inference.py` — three places, all in predicate-read
encoders:

- `check_si` lines 459-468:
  ```python
  own_touched = { ... }
  all_keys = set(range(sk.n_keys)) | set(observed_by_key) | own_touched
  ```
- `check_ser` lines 788-797: same shape.
- `check_strict_ser` lines 1009-1018: same shape.

In all three, **`cross_tx_writes` is omitted**. Adding it makes the
"key-absent-but-reachable-value-matches-predicate" detection fire on
OOR cross-tx inserts.

## Confirmed via mutation, then reverted

Applied a candidate fix to all three encoders:

```python
cross_tx_keys = set()
for other_tid in range(sk.n_txns):
    if other_tid == tid:
        continue
    for op2 in sk.transactions[other_tid].ops:
        if op2.kind in (OpKind.WRITE, OpKind.INSERT, OpKind.DELETE):
            cross_tx_keys.add(op2.key)
all_keys = set(range(sk.n_keys)) | set(observed_by_key) | own_touched | cross_tx_keys
```

Re-run on the witnesses:

| witness | pre-fix | post-fix | expected |
|---------|---------|----------|----------|
| V1 OOR insert + sSER real-time | T/T/T/T | T/T/T/F | T/T/T/F |
| V2 in-range (control) | T/T/T/F | T/T/T/F | T/T/T/F |
| V3 OOR cross-tx phantom + sSER | T/T/T/T | T/T/T/F | T/T/T/F |
| V4 in-range (control) | T/T/T/F | T/T/T/F | T/T/T/F |
| A OOR read-from chain | T/T/T/T | T/F/F/F | T/F/F/F |
| B in-range (control) | T/F/F/F | T/F/F/F | T/F/F/F |

The fix has been **reverted**. `git diff src/jepsen_smt/inference.py`
is empty.

## Practical-impact analysis

**Reachable from the harness?** Yes, like R10 and R11. The PG harness
(`run_postgres_scheduled`) accepts arbitrary keys; `INSERT INTO kv
VALUES (5, 100)` succeeds at any int key. A user-constructed skeleton
with `Op.insert(5, 100), n_keys=1` produces the witness directly.
Adversarial-input-reachable, parallel to R10/R11.

**Soundness story.** Same as R7-R11: under a correctly-behaving SUT, PG
returns rows for all committed inserts so the predicate result-set
includes them — the inflation arm is only triggered by *missing-row*
predicate observations, which a correctly-behaving SUT cannot produce
when the row exists. So this is an **adversarial-input hardening
defect**, not a soundness gap against real PG behavior.

**But the previous rounds had the same caveat** and were each treated
as fix-worthy. By that standard, this is a real find.

## Why the lattice property test was insufficient

The property test was built around the R7-R11 *symptom* (lattice
inversion). The deeper *cause* is encoder asymmetry on the per-key
iteration domain — and the fix shape (extending `all_keys`) is the
same. But there are two distinct families of asymmetry-bug:

1. **Inversion-shaped**: RC iterates a richer domain than SI/SER/sSER →
   lattice inversion when the richer-domain check fires under RC but
   not under SI/SER/sSER. This is the R7-R11 family. Caught by lattice
   property.

2. **Uniform-inflation-shaped**: All four iterate the *same insufficient*
   domain → no lattice inversion, but a missing-row check that should
   reject silently accepts. **This** is the round-12 family. **Not
   caught by lattice property**, because no model has the corrective
   information to reject either.

Round 11's recommendation said: "Replace `for k in range(sk.n_keys)`
with `for k in (set(range(sk.n_keys)) | set(observed_by_key) |
set(own_touched_keys))`. That single change retires the entire R7→R11
family." The recommendation was **necessary but not sufficient** — it
retires the inversion-shaped family, but the union still misses
cross-tx writes, so the uniform-inflation family persists.

## Aggregate stance after 12 rounds

The structural pattern keeps re-appearing: the per-key iteration
domain is locally *correct* if you assume "the universe is
range(n_keys)", but every other path treats the key space as "any
int". Each round finds another universal property that depends on a
key set the per-key loop doesn't iterate.

The R12 fix (adding `cross_tx_keys`) is a 4-line patch and would close
this specific shape. But there's a **meta-meta-defect**: the encoder's
notion of "the key space to check" should be derived from a single
helper — something like:

```python
def _all_relevant_keys(sk, obs, tid, op_idx):
    return (
        set(range(sk.n_keys))
        | set(observed_by_key.keys())          # observed rows
        | own_touched_keys(sk, tid, op_idx)    # reader's own writes
        | cross_tx_writing_keys(sk, tid)       # any other tx's writes
    )
```

shared across check_rc, check_si, check_ser, check_strict_ser. Three
copies of this loop in three encoders is *systemically* fragile.

## Augmented property test recommendation

The lattice property test catches inversion-shape bugs. To catch
uniform-inflation-shape bugs, add a **differential property test**
that compares "verdict on (sk, obs)" against "verdict on (sk', obs')"
where sk' is sk with all OOR keys remapped into range(n_keys) and obs'
is obs with the same remapping. The two verdicts should be **the
same**: an OOR rename is a pure key-relabeling, not a semantic
change. R12's witnesses violate this property in obvious ways
(in-range and OOR variants give different verdicts). 100 cases of
that property test would lock the structural defect.

## Working-tree state at end of round 12

- `RED_TEAM_E13_ROUND12.md` (this file): created.
- `src/jepsen_smt/inference.py`: identical to HEAD (mutation reverted).
- `RED_TEAM_INSERT_DELETE.md`, `scripts/e13_boundary_map.py`,
  `src/jepsen_smt/inference.py`: pre-existing modifications, untouched.
- All other tracked files unchanged.
- Untracked: `.claude/`, `scripts/r7_*.py`, `scripts/r8_*.py`
  (pre-existing).
- `/tmp/r12/{*.py, inference.py.backup, inference.py.backup2,
  big_lattice.log}`: scratch files, not in repo.

`git diff src/jepsen_smt/inference.py` is empty; tree is clean modulo
this report and the pre-existing modifications.

## One-line summary for the orchestrator

Round 11's structural fix retires R7-R11 (verified at 20000 lattice
cases + mutation test). Round 12 found a 12th encoder defect
**outside** the lattice family: missing-row predicate result on an OOR
key inserted by *another* committed tx silently inflates
SI/SER/strict-SER (and is invisible to RC). The lattice property test
cannot detect it. Loop has not converged.
