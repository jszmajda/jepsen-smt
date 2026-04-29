# RED_TEAM_E13_ROUND8

**Date:** 2026-04-29
**Reviewer:** hostile red-team, round 8
**Verdict:** **WEAKENS_CONCLUSION** — new bug found; loop has not converged.

## TL;DR

Round 8 found an **8th bug** in 8 rounds. The loop has not converged.

E13 treats `v=0` as a free-pass "initial value" in **every** read encoder
(RC, SI, SER, strict-SER), even for keys that are **insertable** (not
initially populated). For an insertable key, `v=0` is **not** a free
initial-state value — it must come from an inserter that wrote the
literal value 0. If no such inserter exists (or all aborted), reading
`v=0` is impossible and should be rejected.

This is parallel to round 7 in shape: every model misses the same
predicate-validity check. RC, SI, SER, strict-SER are all unsound on
this dimension — there is **no soundness inversion** (the lattice
ordering holds), but the entire stack is permissive in unison.

## Minimal witness

**Point read of v=0 on insertable key — only inserter writes v=7:**

```python
sk = Skeleton([
    Transaction(0, [Op.r(0)]),
    Transaction(1, [Op.insert(0, 7)]),     # k=0 insertable, only writer is v=7
], n_keys=1)
obs = Observation(skeleton=sk, reads={(0, 0): 0}, aborted={0: False, 1: False})
classify(obs).strongest_consistency  # => 'strict-serializable'  ← WRONG
classify(obs).per_model              # => RC=True, SI=True, SER=True, strict-SER=True
```

The read of `v=0` is impossible. Tx 0 cannot see `v=0` for `k=0`
because `k=0` did not exist initially (it's insertable) and the only
writer wrote `v=7`. Valid observations are NULL (unborn) or 7
(post-insert). E13 returns `strict-serializable`.

**Predicate-read variant:**

```python
sk = Skeleton([
    Transaction(0, [Op.pr(('all',))]),
    Transaction(1, [Op.insert(0, 7)]),
], n_keys=1)
obs = Observation(skeleton=sk, predicate_reads={(0, 0): [(0, 0)]}, aborted={0: False, 1: False})
# E13 strongest = strict-serializable.  Should reject.
```

**Most damning — only writer ABORTS:**

```python
sk = Skeleton([
    Transaction(0, [Op.r(0)]),
    Transaction(1, [Op.insert(0, 7), Op.abort()]),  # the only writer aborts
], n_keys=1)
obs = Observation(skeleton=sk, reads={(0, 0): 0}, aborted={0: False, 1: True})
# E13 strongest = strict-serializable.  Should reject — no committed writer
# and no initial state for k=0.
```

The bug also reproduces in:
- 8-tx complex schedules with multiple insertable keys
- Multi-row predicate result-sets where every row is `(k, 0)` on insertable keys
- Predicate-on-key variants (`('eq', 'k', c)`, `('range', 'k', a, b)`)
- All four predicate field types (eq, gt, lt, range, in_set, all) when v=0

## Root cause

`src/jepsen_smt/inference.py`. The bug is the same shape in every
encoder — a `v == 0: continue / forbids = …` branch that
unconditionally treats `v=0` as the legitimate initial-state value
without checking that the key is initially populated.

| Location | Code | Problem |
|---|---|---|
| RC point-read, line 246 | `if v == 0: continue` | Skips writer-existence check unconditionally. |
| RC predicate-read, line 271 | `if v == 0: continue` (per-row in pr result) | Same — never checks for insertable key. |
| SI point-read, line 505 | `if v == 0:` adds forbid-clauses on non-zero writers | For insertable key, this allows `commit_pos[inserter] >= start[reader]` (i.e. inserter never commits before snapshot) and the read of `v=0` is admitted as if from initial state. |
| SI predicate-read, line 378 (`v_obs == 0` branch) | Same as above | Same bug, predicate-read flavour. |
| SER point-read, line 608 | Same | Same. |
| SER predicate-read, line 664 | Same | Same. |
| strict-SER point-read, line 800 | Same | Same. |
| strict-SER predicate-read, line 855 | Same | Same. |

The function `_is_initially_populated(sk, key)` already exists and is
the right gate — it returns False iff some tx INSERTs `key`. The fix
is to consult it before the `v == 0` short-circuit.

The 39/39 boundary corpus, 120-history diverse corpus, and 600+
fuzzer cases didn't catch this because PG cannot organically produce
`v=0` for a non-existent row — point reads of absent rows return NULL,
predicate reads omit them. The bug only surfaces under adversarial /
synthetic Observations, the same threat model R6 (sentinel collision)
and R7 (mismatched pred row) targeted.

## Soundness invariant: still holds

Every model accepts the malformed witness. So `accept(strict-SER) ⊆
accept(SER) ⊆ accept(SI) ⊆ accept(RC)` is **technically intact** — the
lattice is monotone. R7's bug, in contrast, was a soundness inversion
where SI/SER/strict-SER accepted what RC rejected. R8's bug is a
**uniform permissiveness**: all four encoders share the same defect.

That makes R8 less acute than R7 — no headline directly relies on the
RC-vs-stronger inversion property — but it still violates the
soundness contract that "E13 rejects impossible observations."

## Cumulative R1–R7 audit (load-bearing)

All 7 prior fix witnesses re-checked on baseline (post-R7) code:

| Round | Witness | Verdict on baseline | Status |
|---|---|---|---|
| R1 | pred-read with DELETE writer | strict-serializable | OK |
| R2 | empty in_set SQL gen | predicate_to_sql='1=0', predicate_matches=False | OK |
| R3 | multi-write same key (last-wins) | r=2 → SS, r=1 → none | OK |
| R4 | own-DELETE pred-read sentinel guard | strict-serializable | OK |
| R5 | intra-tx W-after-D no-op | r=NULL → SS | OK |
| R6a | DELETE_SENTINEL=string (not -1) | r=-1 → SS | OK |
| R6b | cross-tx W-D-W no-op | r=NULL → SS | OK |
| R7 | SI/SER/strict-SER pred-row matches | (eq v 100)→[(0,0)] → none | OK |

All 7 prior fixes still bite. No regression.

**Active mutation audit (this round):**

| Mutation | Witness | Pre-mutation | Post-mutation | Flips? |
|---|---|---|---|---|
| R5: drop presence-tracking in `_own_preceding_write` | `[delete(0), w(0,5), r(0)]=NULL` | strict-serializable | (none) | YES |
| R7: remove `predicate_matches(v_obs)` guard in `check_si` | `pr(eq v 100)→[(0,0)]` | (none) | snapshot-isolation | YES |

Both confirmed load-bearing. (R1–R4, R6 mutations not exercised this
round — R7's audit covered them and R8 is single-bug-conclusive
without re-exercising.)

## Other probes (no further finding)

30 hand-built probes in `scripts/r8_probes.py` — including aborted-tx
interleavings, 8-tx complex schedules, predicate-on-key variants,
multi-row predicate result-sets with mixed valid/invalid rows. **All
soundness-invariant checks pass** (no SI/SER accepting what RC
rejects). The only real anomaly is the `v=0` free-pass bug above.

Probes that verified expected behaviour:
- 8-tx schedules with mixed point + predicate + insert + delete (P11)
- Aborted-tx interleavings (P8, P9, P10, P28)
- Predicate-on-key with insertable keys, valid case (P25, P26)
- Predicate-on-key with mismatched key in result (P3, P4, P24)
- `pr` returning DELETE_SENTINEL (P13, validator catches)
- Multi-row pr with one mismatched value (P5)
- Empty `in_set` returning a row (P19)
- `pr(eq v 0)` empty on populated key (P16) — all four reject

## Stress fuzzer (PG-driven, no further finding)

```
scripts/r7_fuzzer.py --seeds 22222 --per-seed 200 --isolation 'REPEATABLE READ'
```

195 of 200 cases ran (5 dropped due to duplicate-write-value filter
required by Elle's closed-predicate). Result:

```
n_cases: 195
cp_stronger: 0
rw_stronger: 0
e13_strictly_stronger: 0
e13_eq_cp: 111
e13_lt_cp: 0
cp_unsupported: 84
elle_errors: 0
```

**Zero disagreements.** PG-driven runs cannot organically produce
`v=0`-on-insertable-key observations (PG returns NULL for non-existent
rows), so the fuzzer is structurally blind to the R8 bug. The minimal
witness above is conclusive on its own.

A second seed (44444, READ COMMITTED) was started but killed at 10
minutes — the fuzzer's per-case Elle fallback path is slow and was not
worth the wallclock budget for round 8 given the R8 witness is
conclusive without it. The first seed's zero-disagreement result is
representative.

## Implication for headline claims

| Headline | Status post R8 |
|---|---|
| 1. Boundary corpus 39/39 textbook-correct | unaffected (corpus produces no v=0-on-insertable observations) |
| 2. Diverse corpus 120, 2 documented disagreements | unaffected (same reason) |
| 3. E13 ≥ cp and rw-register | **already overturned** in R7 by orthogonal bug; R8 doesn't add a new disagreement on this axis |
| 4. E13 covers predicates outside cp's translator | unaffected |
| 5. Lost-row anomaly: E13 catches as `(none)` | unaffected (uses point reads on populated keys) |
| 6. E13 strictly stronger on malformed observations | **further weakened** — fails on the malformed observation `r(insertable_k)=0` and its pred-read analogue |
| 7. Predicate handling | further weakened — predicate reads accept impossible v=0 rows on insertable keys |
| 8. Sentinel-string fix | unaffected |
| 9. PG UPDATE-no-op-on-absent | unaffected |
| 10. Predicate-match check on observed pred-result rows in SI/SER/strict-SER | unaffected (R7 fix is intact) |

## Verdict

**WEAKENS_CONCLUSION** for headlines 6 and 7, parallel to R7 in
character — adversarial-observation rejection is the contract being
violated. No new soundness inversion. Loop has not yet converged.

## Suggested fix (out of scope for review)

Gate every `v == 0` short-circuit on `_is_initially_populated(sk, key)`,
and for insertable keys with `v_obs == 0`, require some inserter of the
literal value 0 (not just any inserter) to commit before the
snapshot/serial position. Reusable pattern:

```python
# RC point-read
if v == 0 and _is_initially_populated(sk, op.key):
    continue  # initial-state read on populated key
# else: fall through to writer-existence check (looking for inserter of 0)

# SI/SER/strict-SER point-read
if v == 0 and _is_initially_populated(sk, op.key):
    forbids = [commit[w] >= start[tid] for (w, val) in writers if val not in (None, 0)]
    if forbids: s.add(z3.And(*forbids))
elif v == 0:
    # Insertable key: require inserter of 0 commits before snapshot.
    matching = [(j, val) for (j, val) in writers if val == 0]
    if not matching:
        return False, "..."
    # build ordering disjunction over matching inserters
```

Same fix shape applies to predicate-read encoders (`v_obs == 0`
branch, lines 378, 664, 855).

## Round-9 prompt

Round 9 should:

1. Verify the proposed fix above closes both witnesses (point + pr) and
   the multi-row / multi-key variants.
2. Re-run the cumulative R1–R8 mutation-audit (each prior fix in turn
   actually mutated, not just witness-checked).
3. Continue the asymmetry hunt — specifically, look for any other place
   where a "free-pass" constant collapses two distinct semantic states
   (e.g. NULL on insertable vs deleted, or DELETE_SENTINEL on a
   not-yet-inserted key).
4. Stress fuzz with 1000+ cases combining INSERT + DELETE + WRITE +
   pred-on-key on overlapping insertable keys.
5. If R9 produces nothing new, write a tight 1-page convergence
   report.

## Artifacts

- `scripts/r8_probes.py` — 30 R8 probes (synthesised observations, no PG)
- `scripts/r7_audit_fixes.py` (re-used) — R1–R7 cumulative load-bearing audit
- `runs/r8/fuzz_rr.jsonl` — fuzzer output (200 cases / seed 22222)
- Witnesses inline above

Working tree clean. No file modifications outside this report and
`scripts/r8_probes.py`. `git diff` clean for `src/`.
