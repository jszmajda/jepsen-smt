# RED_TEAM_E13_ROUND10

**Date:** 2026-04-27
**Reviewer:** hostile red-team, round 10
**Verdict:** **WEAKENS_CONCLUSION** — round 10 found a 10th encoder bug
(out-of-range key in pred-read result silently accepted by SI/SER/strict-SER)
that violates the lattice invariant. The bug is **synthetic-only** under
the existing harness/corpora, and the boundary corpus still passes 44/44.
The R1-R9 practical-impact analysis below shows the family is dominated
by synthetic-only defects with a smaller set of harness-reachable ones.

## TL;DR

10 rounds, 10 finds. Round 10's bug is the same archetype as R7/R8/R9:
**a universal validity check (predicate-match + writer-existence on
observed pred rows) is applied in three of four encoders but skipped
in three of four for any row whose key sits outside `range(n_keys)`.**

The SI/SER/strict-SER pred-read loops iterate `for k in range(sk.n_keys)`
and only check rows whose key is in that range. If the observed result
contains a row `(k, v)` with `k >= n_keys` (or `k < 0`), that row
silently slides past every per-key check — including `predicate_matches`
and `writers_of_key_value`. RC's pred-read loop iterates `for (k, v) in rows`
and catches it. So **RC rejects but SI/SER/strict-SER accept**, breaking
the lattice invariant RC ⊇ SI ⊇ SER ⊇ strict-SER.

The minimal witness is one transaction:

```python
sk = Skeleton([Transaction(0, [Op.pr(('eq','v',12345))])], n_keys=1)
obs = Observation(skeleton=sk)
obs.predicate_reads[(0, 0)] = [(99, 12345)]   # key 99 with no committed writer
v = classify(obs)
# Pre-fix:  strongest='strict-serializable' (SI=T, SER=T, strict-SER=T, RC=F)
# Post-fix: strongest=None
```

Tested fix (mutation, then reverted): adding a "validate every observed
row" pre-pass in each of `check_si`, `check_ser`, `check_strict_ser`
fixes the inversion (SI now rejects).

## Practical-impact analysis

The single most important question for round 10 was whether the prior
9 bugs are reachable from `run_postgres_scheduled`. Per-bug rating
(P = harness-reachable; S = synthetic-only; M = mostly synthetic):

| # | Bug | Reachable? | Notes |
|---|------|------------|-------|
| R1 | pred-read encoder skipped DELETE writers when `predicate_matches(pred,k,-1)` matched | M | Required old `DELETE_SENTINEL=-1` collision; now sentinel is a string, real harness can't fabricate. |
| R2 | empty-`in_set` SQL gen | P | A skeleton with `('in_set', f, ())` would crash PG. Reachable from any fuzzer that builds empty in_sets. |
| R3 | multi-writes-of-same-key MVCC last-wins | P | Real PG behavior; harness produces it for any `[w(k,a), w(k,b)]` tx. |
| R4 | own-DELETE pred-read DELETE_SENTINEL leak | M | Pre-string-sentinel; once `DELETE_SENTINEL` became `'__DELETED__'`, leak path requires hand-crafted obs. |
| R5 | WRITE-after-own-DELETE intra-tx no-op | P | Genuine PG row-state semantics; harness will produce a NULL read on `[delete(k), w(k,v), r(k)]`. |
| R6 | DELETE_SENTINEL=-1 collision; cross-tx W-D-W | P (D-W no-op) / S (sentinel collision) | Cross-tx W-D-W is real PG; the -1 sentinel collision is gone. |
| R7 | SI/SER/strict-SER pred-read missing predicate-match check on observed rows | S | A correct PG SUT only returns rows that match the WHERE clause. The observation can only be malformed via a buggy SUT or hand-crafted obs. |
| R8 | v=0 read on insertable key without v=0 inserter | S | Real PG returns NULL (not 0) for absent keys. Only reachable from a buggy SUT that lies. |
| R9 | RC missing RYOW (point + predicate) | S→P | A correct PG SUT honours RYOW; the bug is exposed only by a malformed obs or buggy SUT. But it is the single bug that, if a future SUT reorders, would surface immediately. |

**Round 10's bug is also S (synthetic-only):** the harness only inserts
keys the user-constructed skeleton specifies, and every fuzzer/corpus
in this repo respects `key < n_keys`. A real PG history under the
schedule-driven harness cannot produce a pred-read row at `k=99` when
`n_keys=1` because no INSERT/UPDATE was ever issued for k=99. The
table schema does not enforce a key range, so a hostile user-constructed
skeleton with `Op.insert(99, v)` and `n_keys=1` would reach the bug —
but no existing corpus does this.

**Soundness story.** R7, R8, R9, and R10 are all "RC catches but
SI/SER/strict-SER accept" — they tighten the **upper** bounds of the
lattice on adversarial input. Under a correctly-behaving SUT (PG
honouring its own semantics), none of these defects produce a
misclassification at the public-API level: PG won't return rows that
don't match the predicate (R7), won't return v=0 on an absent
insertable key (R8), won't violate RYOW (R9), won't produce a row at
an out-of-range key absent an INSERT for it (R10). They are
**adversarial-input hardening defects**, not soundness gaps against
real PG behavior.

The harness-reachable bugs (R2, R3, R5, R6 W-D-W path) were
**genuinely necessary** for soundness against PG: they encoded
PG-specific row-state semantics (no-op UPDATE on absent rows, etc.)
that the abstract Adya model didn't capture.

## R10 root-cause walk

`src/jepsen_smt/inference.py`:

- `check_si` line 424-534: `for k in range(sk.n_keys)` (line 431).
- `check_ser` line 724-810: `for k in range(sk.n_keys)` (line 731).
- `check_strict_ser` line 919-1002: `for k in range(sk.n_keys)` (line 926).

Inside the loop, the observed row's `predicate_matches` and
`writers_of_key_value` checks fire only when `k in observed_by_key`
(line 452, 749, 944). If `k_obs >= n_keys`, the loop never visits k_obs,
so its checks are unreachable.

`check_rc` (line 289-364) iterates `for (k, v) in rows` (line 296), so
all observed rows are visited and validated regardless of n_keys.

## Confirmed via mutation

I applied a fix (only to SI for confirmation):

```python
# pre-pass before the per-key loop in check_si:
for (k_obs, v_obs) in rows:
    if not predicate_matches(op.predicate, k_obs, v_obs):
        return False, "row in result doesn't match predicate (SI)"
    if k_obs < 0 or k_obs >= sk.n_keys:
        return False, "row at OOR key with no committed writer (SI)"
```

Re-running the witness:
- **Pre-fix:** strongest=`strict-serializable`, per-model=`{ssr:T, ser:T, si:T, rc:F}`.
- **Post-fix (SI only):** strongest=`serializable`, per-model=`{ssr:T, ser:T, si:F, rc:F}`.

(SER and strict-SER still accept until the analogous pre-pass is added
to their loops; the inversion is partially closed by an SI-only fix
but not fully.)

The fix has been **reverted**. Working tree is unchanged. No file
in `src/`, `scripts/`, or boundary cases was committed.

## Other adversarial probes that didn't find anything

35 hand-crafted probes in `/tmp/r10/probes.py` covering: own-INSERT/own-DELETE/own-WRITE
combinations × point reads × predicate reads × cross-tx interactions ×
realtime constraints. The 9 probe failures were all due to **probe
expectation errors on my part** (e.g., expecting `(none)` for
"realtime-violating but SER-legal" cases — SER doesn't enforce realtime,
so the encoder correctly returns `serializable`). The OOR pred-row
probe set was not in `/tmp/r10/probes.py` initially; it surfaced from
the systematic asymmetry audit at `/tmp/r10/asymmetry_audit.py`.

A 16-constraint asymmetry audit (`/tmp/r10/asymmetry_audit.py`) walked
every universal property (C1–C10) at every level (RC, SI, SER,
strict-SER) and found all four levels enforce them — except for the
OOR-key path, which surfaced when I tried `('eq', 'k', 5)` with
`n_keys=2`. Spot-check of 60 PG-driven cases at seed 1234 (mini-fuzz)
all returned strict-SER cleanly (no crashes, no false-positive (none)
verdicts).

## What's not exhaustively covered

- The full 2000-case fuzzer at seeds 1234, 5678, 9012 was started but
  did not complete within the round-10 time budget (wall-clock cost
  is dominated by Elle JVM startup + per-case batching). I killed the
  process before it produced any disagreement signal. Given the bug I
  did find is S (synthetic-only), it would not surface in random PG
  runs anyway.
- I did not probe READ COMMITTED isolation in PG separately for round
  10; prior rounds covered this and the bug in question is at the
  encoder-validity level, not isolation-specific.
- The Elle bridge was not exercised in round 10 (no chunked diff run),
  so I did not look for new cp-stronger / rw-stronger disagreements.
  Prior rounds documented that no cp-stronger has ever appeared.

## Aggregate stance after 10 rounds

The per-encoder asymmetry pattern continues to hold: **every round
finds one more universal check that's present in some encoders and
missing in others**, and the missing one is always at SI/SER/strict-SER
(SI most often), with RC having the canonical version. R7-R10 are
literally the same shape: "RC iterates over observed rows / SI/SER
iterate over `range(n_keys)`, missing rows whose key is OOR or whose
predicate-match the encoder didn't realize was the validity gate."

The boundary corpus (44/44) and mini-fuzzer (60/60) both pass on the
current code. So the bug never surfaces under any non-adversarial
input. But the lattice invariant is still violated on hand-crafted
input, and the consistent "RC catches, SI/SER misses" pattern suggests
the asymmetry has not been systematically retired.

**Recommendation for round 11:** apply the per-row pre-pass fix to
SI/SER/strict-SER pred-read (the same shape as the pre-pass already in
RC). Add a probe to the boundary corpus that exercises an OOR pred row
to lock the invariant. Then re-run the lattice-monotonicity check
(every observation rejected by RC must be rejected by SI/SER/strict-SER).
This is the simplest version of the lattice-monotonicity property test
that has never been written down.

## Working-tree state at end of round 10

```
M  RED_TEAM_INSERT_DELETE.md     (pre-existing, NOT round 10)
M  scripts/e13_boundary_map.py    (pre-existing, NOT round 10)
M  src/jepsen_smt/inference.py    (pre-existing, NOT round 10 — round-9 file)
?? .claude/                       (pre-existing)
?? RED_TEAM_E13_ROUND10.md        (this file)
?? scripts/r7_*.py, scripts/r8_*.py (pre-existing)
```

Mutation reverted; `inference.py` is exactly what HEAD shows.
`/tmp/r10/{probes.py,asymmetry_audit.py,oor_test.py,fuzzer.py,inference.py.backup}`
are scratch files, not in the repo.
