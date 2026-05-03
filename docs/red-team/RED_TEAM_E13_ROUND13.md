# RED_TEAM_E13_ROUND13 — convergence

**Date:** 2026-04-27
**Reviewer:** hostile red-team, round 13
**Verdict:** **SUPPORTS_CONCLUSION** — convergence confirmed.
Recommend the loop terminate.

## TL;DR

Round 12 fixed the cross-tx-key gap in `_full_key_universe` and
identified the structural blind spot in the lattice property test:
*uniform-inflation* bugs (all four encoders accept where they should
reject) preserve lattice inclusion and so are invisible to a
monotonicity-only property. Round 13's job was to add a differential
property that detects that family and, with it in place, audit for
any remaining bug class.

I added `scripts/e13_relabel_differential.py`, an OOR-canonicalization
differential. Mutation-test confirmed it has detection power: with the
R12 fix reverted, it surfaces 8/1000 differentials. With the R12 fix
in place, it produces **0/10000** differentials across seeds 1-10.
The original lattice property test also produces 0/10000 inversions
on the same seed envelope.

I hand-crafted six classes of uniform-inflation candidates (predicate-
on-`k` with OOR thresholds across `eq`/`range`/`in_set`/`neq`,
aborted-INSERT visibility, malformed predicate rows). All produce the
expected verdicts. A 5000-case targeted stress run with 'k'-heavy
predicates including OOR thresholds (`('eq','k',99)`,
`('in_set','k',(5,99))`, …) at seeds 1-10 found 0 inversions. The
boundary corpus is 47/47.

No new bug class found. The structural fix from rounds 11-12 closes
the last reachable per-key-iteration-domain defect.

## What round 13 did

### 1. Added the OOR-canonicalization differential

`scripts/e13_relabel_differential.py` generates pairs `(sk_in_range,
sk_oor)` that share the same op stream but differ in `n_keys`. Every
key referenced is INSERTed by some tx, so the two formulations are
semantically identical — the only thing that changes is whether the
encoder's `range(sk.n_keys)` partition labels keys "in-range" or
"OOR". A verdict mismatch is, by construction, a uniform-inflation
bug: the encoder is making a decision based on the literal partition
rather than on the role of the key in the history.

I deliberately restrict to predicates over `'v'` only, because
predicates over `'k'` would couple to the partition and break the
semantic-equivalence property.

**Mutation test for detection power.** I reverted R12's fix (removed
the `cross_tx_keys` branch from `_full_key_universe`) and reran the
differential at 1000 cases × 5 seeds: **8 differentials** surfaced.
The detection mechanism is the round-12 witness shape — cross-tx
INSERT of an OOR key, reader's predicate result empty — appearing
under the canonicalized form where the key is in-range and so caught
by the `range(n_keys)` branch.

After restoring the fix: **0/10000** differentials at seeds 1-10.

### 2. Re-ran the lattice property test at scale

10000 cases (1000 × 10 seeds): **0 inversions**. Cumulative coverage
of inversion-shape and uniform-inflation-shape bugs at this point:
≥ 20000 random cases.

### 3. Hand-crafted predicate-over-`k` candidates

Each tested with `(rc, si, ser, sser)`:

| candidate | obtained | expected | ok |
|-----------|----------|----------|----|
| pr(eq,k,99) RF chain via tx0 INS, tx1 r+w, tx2 r+pr | T,F,F,F | T,F,F,F | yes |
| pr(range,k,50,60) RF chain | T,F,F,F | T,F,F,F | yes |
| pr(in_set,k,(50,99)) RF chain | T,F,F,F | T,F,F,F | yes |
| pr(neq,k,0) cross-tx OOR ins+RF chain | T,F,F,F | T,F,F,F | yes |
| pr(eq,k,99) with ABORTED inserter | T,T,T,T | T,T,T,T | yes |
| malformed row (k=99, pred eq,k,100) | F,F,F,F | F,F,F,F | yes |

All correct. The encoder's "k not in S, visible value at snapshot
doesn't match predicate" branch fires correctly when an OOR key has a
committed inserter that the RF chain forces before the reader's
snapshot.

### 4. OOR-on-k predicate stress

5000 random cases with `'k'`-heavy predicate set including OOR
thresholds (`('eq','k',99)`, `('in_set','k',(0,5,99))`,
`('range','k',5,10)`, etc.) at seeds 1-10: **0 lattice inversions**.

### 5. `_full_key_universe` source audit

The helper unions four sources:
- `range(sk.n_keys)`
- observed-result keys
- reader's own preceding writes (j < op_idx)
- any other tx's writes/inserts/deletes

I checked whether keys could be relevant via additional sources:

- **Reader's own READ ops on key k.** Not needed: if a tx reads k
  without writing it, k's visible value doesn't affect predicate
  semantics — predicate evaluates against (k, v) pairs visible at
  the snapshot, and READ doesn't make k a predicate-relevant key.
  Any writer of k is captured by cross-tx-writes; in-range k is
  captured by `range(n_keys)`.
- **Predicate's `'k'` threshold value (e.g. `('eq','k',99)`).** Not
  needed: if no tx touches k=99 and it's OOR, then 99 simply
  doesn't exist at any snapshot, and an empty result is correct.
  If a tx does touch 99, cross-tx-writes catches it.
- **Other tx's predicate-result-set keys.** Not needed: per-row
  pre-pass ensures each row has a committed source, so any key
  appearing in another tx's pred result already has a writer/inserter
  captured by cross-tx-writes.

No missing source.

### 6. Tx-ordering edge cases

Probed: instantaneous tx (`start_ns == commit_ns`), shared timestamps
across two tx, malformed ordering (`commit_ns < start_ns`), missing
`commit_ns`, boundary `start_ns == commit_ns of another tx`. The SI/
SER encoders use Z3's own start/commit variables (the observation's
timestamps only feed the SSER real-time edges). Malformed input
degrades gracefully: SSER skips the offending real-time edge but does
not silently accept a real anomaly. No bug.

## Aggregate state after rounds 1-13

- 12 fixes applied across rounds 1-12; all locked in by tests.
- Lattice property test: 0 inversions across **20000** cases.
- OOR-canonicalization differential: 0 differentials across **10000**
  cases. Detection power confirmed by mutation test.
- Boundary corpus: 47/47.
- Diverse corpus: 120 histories, 2 cp disagreements (unchanged).

The two property tests jointly cover both bug families that have
appeared in this audit:
1. *Inversion-shape* (R7-R11 archetype) — caught by lattice test.
2. *Uniform-inflation-shape* (R12 archetype) — caught by OOR-canonical
   differential.

A future bug would need to be in a third family (something the OOR-
canonicalization preserves and the lattice preserves). The most
plausible such family would be a missing-source in `_full_key_universe`
that the observation pattern can't expose — but I audited each
plausible source and found no gap.

## Working-tree state at end of round 13

- `RED_TEAM_E13_ROUND13.md` (this file): created.
- `scripts/e13_relabel_differential.py`: created.
- `src/jepsen_smt/inference.py`: identical to HEAD.
- `scripts/e13_boundary_map.py`, `RED_TEAM_INSERT_DELETE.md`: at HEAD
  (the start-of-conversation gitstatus snapshot was stale; both files
  are unmodified now).
- `/tmp/inference_r13_backup.py`, `/tmp/r13_*.py`: scratch.

`git diff` on tracked files is empty.

## Recommendation

**Convergence confirmed. Loop should terminate.**

If a future round is run, the differential-test-augmented property
suite (`e13_lattice_property.py` + `e13_relabel_differential.py`)
should be the entry-point regression check. Both should be kept at
≥ 10K cases per CI run.
