# Red-team review of E13 vs Elle (round 4 — broad fuzzing for convergence)

## Methodology

Round 4 is a follow-up to round-3's multi-write fix. The brief was
"1000+ random fuzzer cases across multiple seeds, looking for any
new disagreement type beyond the documented value-phantom-under-
`('all',)`". The round-3 multi-write fix should have eliminated the
6/100 false-positive cases.

Probes (in `scripts/_red_team_round4.py`, deleted at end of
session along with `scripts/_round4_own_delete_probe.py`):

- **F1. Broad random fuzzer.** 200 cases × 5 seeds = 1000 random
  histories, each at PG-RR and PG-RC (2000 PG runs total). Up to 5
  txns, up to 5 keys (incl. inserted), up to 4 ops/tx. Mixed
  READ/WRITE/PREDICATE_READ/INSERT/DELETE/ABORT, with all 12
  predicate kinds (incl. `in_set` empty/singleton, `range` zero-
  width, `predicate-on-key`, `neq`). **Multi-writes-of-same-key
  explicitly biased on (round-3 regression target).** Globally-
  unique values per write to honor cp's WR-uniqueness. Serial
  schedules.
- **F2. Lattice-walk + targeted probes.** Hand-crafted edge cases
  for own-DELETE + predicate-read interactions, INSERT-WRITE-DELETE
  chains, and `commit_pg_lostrow_pred` shapes (`/tmp/round4_*.py`,
  also deleted).

Mutation budget: 1 mutation, applied to `src/jepsen_smt/inference.py`
to fix the finding-1 bug. Verified by stash-and-rerun (probes pass
with patch, 11/13 fail without it). Patch left in working tree
uncommitted for the orchestrator's review.

## Convergence numbers

```
                              RR (REPEATABLE READ)   RC (READ COMMITTED)
  total cases classified                      1000                  1000
  PG runtime errors                              0                     0
  cp unsupported (translator gap)              880                   880
  E13 vs cp disagreements                        0                     0
  E13 vs rw-register disagreements              72                    32
  >>> E13 strictly weaker than cp                0                     0
  >>> E13 strictly weaker than rw-register       0                     0
```

**Combined: 2000 fuzzer cases at 5 seeds × 2 isolation levels.
Zero soundness issues against cp. Zero "E13 weaker than" cases
against either oracle.**

The 104 rw-register "disagreements" are all cases where **E13 is
stronger than or equal to** rw-register:

```
  (e13, rw, cp) -> count
  RR:  ('s-ser', 'ser',  'unsupp')   50
       ('s-ser', 'rc',   'unsupp')   16
       ('s-ser', 'ser',  's-ser')     4
       ('s-ser', 'rc',   's-ser')     2
  RC:  ('s-ser', 'ser',  'unsupp')   21
       ('s-ser', 'rc',   'unsupp')    7
       ('s-ser', 'ser',  's-ser')     2
       ('s-ser', 'rc',   's-ser')     2
```

In every cp-supported case (10 of 104) cp's verdict matches E13's
exactly. The 94 `cp=unsupp` cases are predicates outside cp's
translator (the round-3 finding-2 cosmetic gap). The cases where
rw-register reports `rc` while E13 reports `s-ser` are
`r(0)=null` reads of keys deleted by another tx — rw-register
doesn't model deletions sufficiently to vouch for higher levels;
E13 does (since round-3 closed the lost-row gap).

## Specific findings

### Finding 1: own-DELETE then predicate-read leaks the DELETE_SENTINEL value through `predicate_matches`.

`DELETE_SENTINEL = -1` (an `int`, not a typed sentinel). The SI,
SER, and strict-SER encoders' predicate-read RYOW branches at
`src/jepsen_smt/inference.py:300` (and parallel at `:585`, `:771`)
test:

```python
own_v = _own_preceding_write(sk, tid, op_idx, k)
if own_v is not None:
    if k in observed_by_key:
        if (observed_by_key[k] != own_v
                or not predicate_matches(op.predicate, k, own_v)):
            s.add(z3.BoolVal(False))
    else:
        if predicate_matches(op.predicate, k, own_v):
            s.add(z3.BoolVal(False))
    continue
```

When `own_v == DELETE_SENTINEL == -1`, the second branch (`k not
in observed_by_key`) calls `predicate_matches(pred, k, -1)`. For
predicates whose value-domain happens to include `-1`, this returns
**True**, which then forces the encoder to add `BoolVal(False)` —
i.e., **rule out SI/SER/strict-SER for a perfectly valid history
in which the tx deleted the row and correctly didn't see it.**

Concrete failing predicates (sentinel `-1` matches):

```
  predicate_matches(('lt',     'v', 0),         k, -1) = True   (-1 < 0)
  predicate_matches(('gt',     'v', -10),       k, -1) = True   (-1 > -10)
  predicate_matches(('range',  'v', -10, 10),   k, -1) = True   (-10 <= -1 <= 10)
  predicate_matches(('in_set', 'v', (-1,)),     k, -1) = True
```

Even harmless predicates like `('all',)` and `('neq', 'v', 100)`
also match the sentinel and trigger the bug.

#### Concrete failing case

```
T0: delete(0)  pr(('all',))           # T0 deletes key 0, then predicate-reads
schedule: serial
isolation: PG-RR
observation: pr returns []   (correct — row absent)
```

- E13 verdict (without the fix): `read-committed`.
- Textbook: `strict-serializable` (T0 deletes, sees the row gone in
  its own pred-read; ideal MVCC behaviour).
- cp verdict: untranslatable (`('all',)` isn't `[:= N]`), so cp is
  silent; the cp-supported probe with `pr(('eq', 'v', 0))` exposes
  the same bug.

Eleven of thirteen targeted own-DELETE probes failed before the fix.
After the fix all eleven pass; the remaining two (`(none)` cases —
RYOW violations against the RC encoder) intentionally don't match
(`got=rc`, not `got=(none)`) because RC doesn't enforce RYOW for
predicate reads. That's a known existing characteristic, unrelated
to this finding.

#### Why the fuzzer found it

Round-3 fuzzer generated 1-3 ops/tx and didn't bias toward INSERT/
DELETE; round-4 fuzzer generates up to 4 ops/tx with explicit
INSERT/DELETE chains and 12 predicates including ones with negative
literals (`gt,v,-10`, `range,v,-10,10`, `in_set,v,(-1,)`). The
combination "own DELETE precedes a predicate-read of the same key,
predicate domain accepts `-1`" is a small target — it didn't
surface in the diverse corpus or boundary corpus because those
hand-crafted cases use only positive literals.

#### Why it didn't show up in the round-4 fuzzer disagreements list

Subtle: the fuzzer produces serial schedules, so own-DELETE within
the SAME tx that pred-reads is rare (the fuzzer puts each op in
sequence; for the bug to bite via the sentinel-leak path we need
`(delete(k), pr(P))` adjacent in the SAME tx). The fuzzer
**did** generate a few such cases (we saw them in the disagreements
JSONL — e.g. seed=101 case=57 has T1 with `delete(2), delete(0),
pr(in_set,v,())` — the empty `in_set` doesn't match anything so
the bug doesn't fire there). The targeted probes
(`scripts/_round4_own_delete_probe.py`) found and isolated it.

#### Fix (verified, kept in working tree, uncommitted)

```python
own_v = _own_preceding_write(sk, tid, op_idx, k)
if own_v is not None:
    # Own preceding DELETE: row is absent at this read regardless
    # of what value the sentinel notionally "matches" against
    # the predicate. Per RED_TEAM_E13_ROUND4 finding 1.
    if own_v == DELETE_SENTINEL:
        if k in observed_by_key:
            # Reader sees a row it deleted itself — RYOW violation.
            s.add(z3.BoolVal(False))
        # else: absent as expected, no constraint
        continue
    if k in observed_by_key:
        ...
```

Applied identically to `check_si` (line ~303), `check_ser` (~588),
and `check_strict_ser` (~774). Verified:

- Targeted probes (13 cases): 11 fail without fix → 0 fail with fix
  (the 2 remaining mismatches are RC RYOW questions, independent).
- Round-4 fuzzer (1000 + 1000 cases): 0 weaker-than-cp cases.
- Boundary corpus (29 cases): unchanged (29/29 OK).
- Diverse corpus (120 cases): unchanged (2 documented disagreements,
  both `S1-write` and `S7 value_phantom_all` at PG-RC under
  `('all',)`, identical to round-3 baseline).

This is a real soundness fix, not just a verdict-strengthening one:
**before the fix, E13 produced false-positive anomaly verdicts**
(`rc` instead of `s-ser`) on the targeted probes — same shape as
round-3's multi-write bug, different mechanism.

### Finding 2: cp translator coverage gap is severe (information, not a bug).

880/1000 (88%) of round-4 fuzzer cases have `cp=unsupported`. This
is finding-2 from round 3 still standing: cp's translator only
handles `:true` and `[:= N]`; everything else (range, gt/lt, neq,
in_set, predicate-on-key) gets reported as untranslatable. Round 3
recommended either extending `translate-predicate` or running our
canonicalization on the bridge side. Neither has been done.

Implication for round-4: the convergence claim ("E13 vs cp = 0
disagreements over 2000 cases") is real but narrow — **only the
120 cp-supported cases actually exercise cp.** The other 880
contribute nothing to the cp-vs-E13 comparison. This isn't new (it
was the right-shape gap in round 3) but it's worth flagging
explicitly: "2000 cases" sounds bigger than "120 cp-checked cases".

The 120 cp-supported cases all show `cp == E13`. So within cp's
support: convergence is clean.

### Finding 3: rw-register weakens on absent-key reads (intentional, by design).

72 + 32 = 104 cases of `E13=s-ser, rw-register != s-ser`. Every
one has the same structural shape: a tx executes a `read(k)` and
sees `null` because some other tx deleted `k`. rw-register treats
"a write" and "a read" symmetrically and doesn't have first-class
deletion semantics; the absent-row read confuses it into reporting
weaker levels.

E13 (post-round-3) does have first-class deletion semantics
(`_writers_of_key` yields DELETE_SENTINEL for committed deleters,
the encoder distinguishes "key absent because deleted" from "key
returned 0 because never written"). So E13 correctly says s-ser
where rw-register can only manage ser or rc.

This is **strictly stronger inference** by E13, not a bug, and it
holds up the round-3 claim 5 (lost-row inference power) under
fuzzing.

## Bottom line

**WEAKENS_THEN_STRENGTHENS.**

Round 4 found one new soundness bug (finding 1: DELETE_SENTINEL
leaks through `predicate_matches` in own-DELETE+pred-read RYOW
short-circuits across SI/SER/strict-SER encoders). Pre-fix, this
caused E13 to produce false-positive anomaly verdicts whenever a
tx deleted a key and then predicate-read it under any predicate
whose value-domain accepts `-1`.

Post-fix, **convergence holds across 2000 fuzzer cases at 5 seeds,
2 isolation levels, with 0 weaker-than-cp / 0 weaker-than-rw-
register cases.**

For all headline claims:

- **Claim 1** (boundary 29/29): SUPPORTS, unchanged.
- **Claim 2** (diverse 120, 2 disagreements): SUPPORTS, unchanged.
- **Claim 3** (E13 never weaker than cp): SUPPORTS post-fix. **The
  unfixed code is weaker** on the own-DELETE+pred-read class — same
  pattern as round-3's multi-write bug.
- **Claim 4-7**: unchanged.

Round 4 produced **one substantive new finding** (own-DELETE
sentinel leak) and **two re-confirmations** of round-3 findings
(cp translator gap, lost-row inference power). The fuzzer otherwise
shows convergence: no new bug class beyond the documented value-
phantom-under-`('all',)` one.

## Recommended actions

**Finding 1 (high priority).** Land the patch already in the
working tree:

```
src/jepsen_smt/inference.py
  +9 lines around L300 (check_si)
  +6 lines around L585 (check_ser)
  +6 lines around L771 (check_strict_ser)
```

Diff is purely additive (an early `continue` for the DELETE_SENTINEL
case before the `predicate_matches` call). No regressions on
boundary or diverse corpora. Recommended commit message:
"Fix DELETE_SENTINEL leak through predicate_matches in own-DELETE
RYOW short-circuit (RED_TEAM_E13_ROUND4 finding 1)".

**Finding 2 (still low priority).** Same recommendation as round
3 — extend `translate-predicate` or run canonicalization on the
bridge side. Round-4 makes it more pressing because the headline
"2000 fuzzer cases" reduces to 240 cp-supported cases (12% effective
coverage). If we want the convergence claim to feel quantitatively
solid, this gap should be closed.

**Finding 3 (no action).** Stronger E13 inference vs rw-register on
absent-key reads is the desired direction. The 104 disagreements
are favorable.

## Convergence claim, restated honestly

"2000 random fuzzer cases at 5 seeds × 2 PG isolation levels (PG-RR,
PG-RC), with the round-3 multi-write fix and round-4 own-DELETE
sentinel fix both applied, produce **zero cases where E13 is weaker
than cp or rw-register.** Of those, 240 (12%) are within cp's
translator support; the remaining 1760 exercise predicates cp can't
translate. Within cp-supported coverage, E13 ≡ cp."

This is the strongest convergence statement the data supports. It
is materially stronger than round 3's "100 fuzzer cases, post-multi-
write-fix" (which had a latent finding-1 bug because round-3 didn't
generate negative-literal predicates).

---

**Working tree state at end of round-4:**

- `src/jepsen_smt/inference.py`: 21 lines added (the finding-1 fix
  for SI/SER/strict-SER predicate-read RYOW). Uncommitted but
  load-bearing — should be landed as a normal commit.
- `RED_TEAM_E13_ROUND4.md` (this file): created.
- `scripts/_red_team_round4.py` and
  `scripts/_round4_own_delete_probe.py`: deleted, per round-3
  convention (red-team scripts are session artifacts).
- `/tmp/round4_*.{py,jsonl,log}`: left in place; the disagreement
  JSONLs (`/tmp/round4_disagreements_rr.jsonl`,
  `/tmp/round4_disagreements_rc.jsonl`,
  `/tmp/round4_verify_rc.jsonl`) corroborate the convergence
  numbers in this report.
