# RED_TEAM_E13_ROUND11

**Date:** 2026-04-27
**Reviewer:** hostile red-team, round 11
**Verdict:** **WEAKENS_CONCLUSION** — round 11 found an 11th encoder
defect of the same archetype as R7, R8, R9, R10: **a universal RYOW
check on predicate-reads is enforced for in-range keys but skipped for
OOR own-touched keys**, breaking lattice monotonicity. Boundary corpus
still 45/45. Out of a fresh 2000-case random fuzz, 2 cases independently
re-discovered the bug — i.e. it surfaces under adversarial random input,
not just the hand-crafted witness.

## TL;DR

The pattern continues: **RC iterates `own_touched_keys` for the
predicate-read RYOW check; SI/SER/strict-SER iterate `range(n_keys)`.**
Pre-R10, both RC's row-validity check and SI/SER/strict-SER's row-validity
check had this asymmetry; R10 closed it for the *observed-row* validity.
R11 closes it for the *RYOW-on-own-write* check.

Minimal witness:

```python
sk = Skeleton([Transaction(0, [Op.w(99, 5), Op.pr(('eq', 'v', 5))])], n_keys=1)
obs = Observation(skeleton=sk)
obs.predicate_reads[(0, 1)] = []   # tx own-wrote (99,5); empty result violates RYOW
v = classify(obs)
# Pre-fix: strongest='strict-serializable' (RC=F, SI=T, SER=T, strict-SER=T)
# Post-fix: strongest=None
```

Lattice inversion confirmed: RC rejects, SI/SER/strict-SER all accept,
which violates RC ⊇ SI ⊇ SER ⊇ strict-SER.

## Code locations

`src/jepsen_smt/inference.py`:

- `check_rc` lines 328–364: iterates `for k in own_touched_keys` —
  set computed from the tx's own preceding WRITE/INSERT/DELETE ops,
  which can include OOR keys. The RYOW check at line 359 catches
  "own write matches predicate but row missing" for ANY key.
- `check_si` lines 453–471: iterates `for k in range(sk.n_keys)`. If
  the tx's own preceding write was at `k_oor >= n_keys` or `k_oor < 0`,
  the loop never visits k_oor, so the RYOW check at line 470
  (`predicate_matches(...) and not in observed_by_key → s.add(False)`)
  is unreachable.
- `check_ser` lines 773–788: same shape, same gap.
- `check_strict_ser` lines 985–1000: same shape, same gap.

## Characterization across variants

I generated 9 variant probes; 4 inversions and 5 clean rejections.
Inversions are exactly the cases where the OOR own-write **matches the
predicate but is missing from the result** (the RYOW absence-check arm):

| # | Witness | RC | SI | SER | sSER | Inversion? |
|---|---------|----|----|-----|------|------------|
| V1 | own w(99,5), pr(eq,v,5)=[] | F | T | T | T | YES |
| V2 | own insert(99,5), pr(eq,v,5)=[] | F | T | T | T | YES |
| V3 | own w(99,5), pr(all)=[(99,7)] (RYOW value mismatch) | F | F | F | F | no — caught by per-row pre-pass via `_writers_of_key_value` |
| V4 | own delete(99), pr(all)=[(99,7)] (RYOW deleted leak) | F | F | F | F | no — same as V3 (per-row pre-pass) |
| V5 | own w(0,5), pr(eq,v,5)=[] (in-range RYOW) | F | F | F | F | no — k=0 is in `range(n_keys=1)` |
| V6 | own w(2,5), n_keys=2, pr(eq,v,5)=[] (k=2 OOR) | F | T | T | T | YES |
| V7 | own w(-1,5), pr(eq,v,5)=[] (negative key OOR) | F | T | T | T | YES |
| V8 | cross-tx tx0 w(99,5), tx1 pr(eq,v,5)=[] (cross-tx phantom on OOR) | T | T | T | T | no — cross-tx phantoms on OOR are not RYOW |
| V9 | aborted writer (99,5), tx1 pr(eq,v,5)=[(99,5)] | F | F | F | F | no — caught by per-row pre-pass (no committed writer) |

The bug is specifically the **own-write-matches-predicate-but-row-missing**
arm. The other arms (V3, V4, V9) are caught by R10's per-row pre-pass
because the row IS present in the result and `_writers_of_key_value`
finds nothing.

## 2000-case random fuzz

Five fresh seeds (10001, 20002, 30003, 40004, 50005), 400 cases per seed,
random skeletons mixing R/W/INSERT/DELETE/PR with random observed values
including some adversarial choices (DELETE_SENTINEL, OOR keys, edge
values like INT_MIN/INT_MAX).

```
=== 2000 cases run, 2 lattice inversions ===
  seed=10001 i=65   rc=F si=T ser=T sser=T   tx0=[w(6,5), pr(neq,v,0)] n_keys=1, pred_reads={(0,1):[]}
  seed=10001 i=202  rc=F si=T ser=T sser=T   tx0=[r(0), w(-2,INT_MAX), pr(neq,v,5)] n_keys=1, pred_reads={(0,2):[(0,0)]}
```

Both are instances of the R11 archetype (own write at OOR key, row
missing from a pred result whose predicate matches). 2/2000 = **0.1%
hit rate** under adversarial random observations — small but nonzero.

## Cumulative R1-R10 regression

Re-tested every prior round's witness on HEAD code:

```
[PASS] R2 empty in_set with rows in result
[PASS] R3 r(0)=5 after [w(0,5),w(0,7)] (last-wins=7)
[PASS] R4 pred result contains DELETE_SENTINEL row
[PASS] R5 r(0)=5 after [delete(0), w(0,5)] (UPDATE no-op)
[PASS] R6 cross-tx r(0)=7 after [w(0,5),delete(0),w(0,7)]
[PASS] R7 pred=(eq,v,100) result=[(0,5)] mismatch
[PASS] R8 r(0)=0 on insertable key, no v=0 inserter
[PASS] R9 r(0)=7 after own w(0,5) (RYOW)
[PASS] R10 pred result has OOR key (99,12345)
```

All 9 prior fixes still bite. The R11 finding is genuinely new.

## Confirmed via mutation, then reverted

Applied a minimal fix to `check_si` only:

```python
# Extend the per-key loop with the tx's own-touched OOR keys so the
# RYOW check covers writes/inserts/deletes outside range(n_keys).
own_touched_oor = set()
for j, prev_op in enumerate(sk.transactions[tid].ops):
    if j >= op_idx:
        break
    if prev_op.kind in (OpKind.WRITE, OpKind.INSERT, OpKind.DELETE):
        if prev_op.key < 0 or prev_op.key >= sk.n_keys:
            own_touched_oor.add(prev_op.key)
for k in list(range(sk.n_keys)) + sorted(own_touched_oor):
    # ... existing per-key body unchanged ...
```

Re-run on the 9 variant probes:
- **Pre-fix**: V1, V2, V6, V7 — `rc=F si=T ser=T sser=T` (inversion)
- **Post-fix (SI only)**: V1, V2, V6, V7 — `rc=F si=F ser=T sser=T` (SI side closed; SER/strict-SER still inverted, as expected — the same fix would need to be applied to all three encoders).

The fix has been **reverted**. `git diff src/jepsen_smt/inference.py` is empty.

## Practical-impact analysis

**Reachable from `run_postgres_scheduled`?** No. PG's `kv` table is
created with `k INT PRIMARY KEY` and the harness only INSERTs keys
`0..n_keys-1` at setup. A user-constructed skeleton with `Op.w(99, 5)`
when `n_keys=1` would issue `UPDATE kv SET v=5 WHERE k=99`, which PG
silently no-ops (zero rows updated). The pred-read result would then
correctly omit (99, 5). So the harness produces a *consistent*
observation — no inversion at the SUT level.

But: a hostile user-constructed skeleton with `Op.insert(99, 5)`
followed by an empty pred result *would* exercise the inversion under
the harness, because PG would actually insert k=99 and any pred
matching v=5 would return (99, 5), and an empty result would be a real
RYOW violation. The harness `run_postgres_scheduled` accepts arbitrary
keys and doesn't restrict to `range(n_keys)`, so the bug is
**adversarial-input-reachable**, parallel to R10.

**Soundness story.** R7, R8, R9, R10, R11 are all "RC catches but
SI/SER/strict-SER accept" — they tighten the upper bounds of the
lattice on adversarial input. Under a correctly-behaving SUT, none
produce a misclassification at the public-API level. They are
**adversarial-input hardening defects**, not soundness gaps against
real PG behavior.

## Why this wasn't caught before

The R10 boundary case `OOR-key in pred-result (lattice inversion)`
exercises the *observed-row-with-OOR-key* path. R10's per-row pre-pass
fix iterates `for (k, v) in rows` and rejects rows whose key has no
committed writer — which includes every OOR key (since no committed tx
has effective state at any OOR key without being OWN-mentioned by the
reader, but the pre-pass excludes the reader's own contribution via
`_writers_of_key_value` which DOES include the reader). The R10 fix
blocks the **row-IS-IN-result** OOR path.

The R10 fix did **not** affect the **row-IS-MISSING-from-result** OOR
path, because the per-row pre-pass only walks rows present in the
result. The per-key loop later does the missing-row RYOW analysis, but
only for `k in range(n_keys)`. Result: V1/V2/V6/V7 (own-write-OOR,
row-missing) slip through.

## Aggregate stance after 11 rounds

11 rounds, 11 finds, all from the same family — encoder asymmetries
where RC enforces a universal property over a richer key set
(`own_touched_keys` or `for (k, v) in rows`) than SI/SER/strict-SER
(`range(n_keys)`).

The pattern is **systemic in the codebase**: the per-key SI/SER/strict-SER
loops are written assuming "the universe of keys is `range(n_keys)`"
but every other path (the observation, the SUT, the helpers like
`_writers_of_key_value`, `_own_preceding_write`) treats the key space
as "any int". Each round finds another universal check that depends on
the full key space and fails when restricted to `range(n_keys)`.

**Recommendation for round 12 (if any):** stop chasing instances and
fix the meta-defect — replace `for k in range(sk.n_keys)` in all three
SI/SER/strict-SER predicate-read encoders with
`for k in (set(range(sk.n_keys)) | set(observed_by_key) | set(own_touched_keys))`.
That single change retires the entire R7→R11 family. Then add a
property test: for every observation in the boundary corpus, the four
per-model verdicts must satisfy lattice monotonicity. The 45-case
corpus + 2000-case fuzzer + lattice-monotonicity property would lock
the invariant against future regressions.

The boundary corpus already exercises R10's OOR-row case; adding R11's
OOR own-write missing-row case would lock R11 too.

## Working-tree state at end of round 11

- `RED_TEAM_E13_ROUND11.md` (this file): created.
- `src/jepsen_smt/inference.py`: identical to HEAD (mutation reverted).
- All other tracked files unchanged.
- Untracked: `.claude/`, `scripts/r7_*.py`, `scripts/r8_*.py` (all pre-existing).
- `/tmp/r11/{asymmetry_audit.py, probe1.py, probe2.py, r11_variants.py, cumulative_check.py, big_fuzz.py, inference.py.backup}` are scratch files, not in repo.

`git diff src/jepsen_smt/inference.py` is empty; tree is clean modulo
this report and pre-existing untracked files.
