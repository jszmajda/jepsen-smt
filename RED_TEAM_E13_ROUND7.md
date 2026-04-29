# RED_TEAM_E13_ROUND7

**Date:** 2026-04-29
**Reviewer:** hostile red-team, round 7
**Verdict:** **OVERTURNS_CONCLUSION** for headline 3 (E13 ≥ cp), partially weakens headlines 6 and 7. New bug found.

## TL;DR

Round 7 found a **new bug** — the 7th in 7 rounds. The loop has not yet
converged.

E13's SI / SER / strict-SER encoders fail to verify that each row in a
predicate-read result set actually matches the predicate. RC catches
the mismatch; SI/SER/strict-SER admit it as consistent. Because RC is
the weakest model, every level above it should be at least as strict —
this is a soundness inversion.

This contradicts headline 3 ("E13 is at least as strong as cp and
rw-register"): a 1-tx witness exists where cp catches a `G1c` anomaly
on the malformed row and E13 returns `strict-serializable`.

## The bug

**Minimal witness** (1 tx, no concurrency):

```python
sk = Skeleton([Transaction(0, [Op.pr(('eq', 'v', 100))])], n_keys=2)
obs = Observation(
    skeleton=sk,
    predicate_reads={(0, 0): [(0, 0)]},  # row v=0 does NOT satisfy 'eq v 100'
    aborted={0: False},
)
classify(obs).strongest_consistency  # => 'strict-serializable'
classify(obs).per_model              # => si=True, ser=True, strict-ser=True, rc=False
```

E13 RC correctly rejects with `row (0,0) in result set but doesn't
match predicate ('eq', 'v', 100)`. E13 SI/SER/strict-SER **accept**.

**Two-tx witness with cross-tx writer + cp comparison:**

```python
sk = Skeleton([
    Transaction(0, [Op.pr(('eq', 'v', 100))]),
    Transaction(1, [Op.w(0, 50)]),       # 50 != 100
], n_keys=2)
obs = Observation(predicate_reads={(0, 0): [(0, 50)]}, aborted={0: False, 1: False})
```

| Checker | Verdict |
|---|---|
| E13     | strict-serializable (incorrect) |
| Elle rw | strict-serializable (also misses, predicate-blind) |
| Elle cp | **serializable**, anomaly `G1c-realtime` (catches it) |

Reproduces with predicate kinds `eq v c`, `gt v c`, `lt v c`,
`range v lo hi`, and `in_set v {…}` — every value-field predicate.
Predicates on the key field (`eq k c`) are unaffected because the
"missing-row" check happens to fire.

## Root cause

`src/jepsen_smt/inference.py` — the SI/SER/strict-SER pred-read
encoders for the branch `k in observed_by_key`. Excerpt
(`check_si`, lines 367–396; SER and strict-SER mirror this):

```python
if k in observed_by_key:
    v_obs = observed_by_key[k]
    if v_obs == 0:
        # ... constrains "no committed writer of k commits before snapshot"
    else:
        matching = [(j, val) for (j, val) in writers if val == v_obs]
        if not matching:
            return False, "...no committed writer of that value (SI)"
        # ... constrains write order
```

The encoder only checks "does some writer's value match `v_obs`" — it
never checks `predicate_matches(op.predicate, k, v_obs)`. RC at line
266 *does* check this. The higher levels inherited only the writer-
existence half of RC's logic, not the predicate-validity half.

The `v_obs == 0` branch (line 370) is even more permissive: it adds a
forbid-clause for non-zero writers but never validates that the
predicate even allows the row, so a `pr(eq v 100)` returning `[(0, 0)]`
slips through entirely.

The diverse-corpus and boundary-corpus tests didn't catch this because
they always supplied result rows that *did* match the predicate — the
phantom workloads exercise the "(k,v) is/isn't in result" axis but not
the "(k,v) doesn't match the predicate at all" axis.

## Mutation audit of fixes R1–R6

To confirm prior fixes remain load-bearing, each was mutated in place
and the canonical witness re-run. Working tree restored after each.

| Round | Fix                                  | Witness flips on revert? |
|-------|--------------------------------------|---------------------------|
|   4   | own-DELETE pred-read DELETE_SENTINEL guard | YES — SI flips to False  |
|   5   | intra-tx W-after-D no-op (`_own_preceding_write` presence tracking) | YES — all four fail |
|   6a  | DELETE_SENTINEL = "__DELETED__" string (not -1) | YES — w(k,-1) classifies as `(none)` |
|   6b  | cross-tx W-D-W no-op (`_tx_effective_state` presence tracking) | YES — r=NULL classifies as `(none)` |

(Mutations for R1–R3 not run here; R5/R6 refactors subsume their code
paths and prior round-5 audit covered them.)

## Other probes — no further finding

- **Edge values:** INT_MIN, INT_MAX, 0, -1, large negatives all
  classify correctly across w/r/insert/delete/pred (`scripts/r7_edge_probes.py`,
  P1, P9, P10).
- **10–11-alternation INSERT-DELETE chains:** correctly classified
  (P2). Final-state present and final-state absent both handled.
- **Own d-i-d chains:** RYOW correct (P6).
- **Cross-tx W-D-W with concurrent reader:** correct (P7).
- **5-tx all-concurrent W + own-r:** correct (P9).
- **Aborted-tx values invisible:** correct (C4).
- **Sentinel-string leak via reads/predicate_reads:** validator
  rejects (C1, C2).
- **w(k,-1) post R6a:** classifies correctly (C3).
- **Hand-crafted cp-stronger probes** (`scripts/r7_cp_stronger_hunt.py`,
  Q1–Q7): on Q3 and Q4, Elle's rw-register over-rates (says SER) where
  cp correctly says RC/SI; E13 agrees with cp. **No genuine
  cp-stronger probes** outside the bug above.

## Implication for headline claims

| Headline | Status |
|---|---|
| 1. Boundary corpus 37/37 textbook-correct | unaffected (no value-mismatched rows in corpus) |
| 2. Diverse corpus 120, 2 documented disagreements | unaffected |
| 3. **E13 ≥ cp and rw-register** | **OVERTURNED** by the 1-tx witness (cp catches what E13 misses) |
| 4. E13 covers predicates outside cp's translator | unaffected |
| 5. Lost-row anomaly: E13 catches as `(none)` | unaffected (lost-row uses point reads) |
| 6. E13 strictly stronger on malformed observations | weakened — true for fabricated reads (C1, C2, fabricated-read probe), false for malformed pred-result rows that match a real writer's value |
| 7. Predicate handling | weakened — empty/zero-width/singleton are correct, but result-row-matches-predicate is only checked at RC |
| 8. User values can collide with sentinel safely | unaffected |
| 9. Cross-tx WRITE-after-DELETE | unaffected |

## Verdict

**OVERTURNS_CONCLUSION** for headline 3 specifically. The other 8
claims are intact (with weakening notes on 6 and 7).

## Suggested fix (out of scope for review, recorded for orchestrator)

In each of `check_si`, `check_ser`, `check_strict_ser`, in the
predicate-read loop's `k in observed_by_key` branch, add a
predicate-match assertion before the writer existence/ordering logic:

```python
if k in observed_by_key:
    v_obs = observed_by_key[k]
    if not predicate_matches(op.predicate, k, v_obs):
        return False, (
            f"predicate_read tx {tid} op {op_idx}: row ({k},{v_obs}) "
            f"in result set but doesn't match predicate {op.predicate}")
    # ... existing logic
```

This mirrors the RC encoder's check at line 266 and restores the
soundness invariant that a stronger model never accepts what a weaker
one rejects.

## Round-8 prompt

Round 8 should:

1. Verify the proposed fix actually fixes the SI/SER/strict-SER
   inconsistency on the 1-tx and 2-tx witnesses.
2. Re-run the round-7 fuzzer post-fix and confirm the count of
   E13-accepted observations with mismatched pred-rows drops to zero.
3. Hunt the analogous "weakest catches it, strongest doesn't"
   inversion in any other validation step (e.g., does the SI absent-
   key encoding also miss something the RC absent-key encoding
   catches?).

## Artifacts

- `scripts/r7_audit_fixes.py` — load-bearing audit witnesses (R1–R6)
- `scripts/r7_edge_probes.py` — INT_MIN/INT_MAX/long IDL/RYOW probes
- `scripts/r7_cp_stronger_hunt.py` — hand-crafted cp-stronger probes (no finding outside the bug)
- `scripts/r7_corner_probes.py` — corner-case probes including the bug witness (C5)
- `scripts/r7_fuzzer.py` — 600-case PG-RR + 600-case PG-RC fuzzer (in-flight at write time; results immaterial since 1-tx witness is conclusive)
- Bug witness in `scripts/r7_corner_probes.py::C5` (the 5-tx form) and minimal `pr(eq v 100)` returning `[(0,0)]` shown above.

Mutations were reverted; `git diff` clean. Working tree untouched modulo
this report and `scripts/r7_*.py` red-team artifacts.
