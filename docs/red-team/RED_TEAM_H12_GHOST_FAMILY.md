# RED_TEAM_H12_GHOST_FAMILY

**Target:** H12 E1 — GhostFamily API on top of substrate-hardened encoder.
**Commit:** `6700718` on branch `worktree-agent-aef12367f5da6cff6`.
**Reviewer mode:** hostile, context-free.
**Verdict:** **PARTIAL — survives core soundness attacks, but two non-trivial
new findings beyond the experimenter's named limitations.**

The encoder substrate (consistent_with) holds up. The forced/free
decomposition has two real problems I found that the experimenter did
not name. The 29/29 number is technically true but the committed
artifact doesn't demonstrate it.

---

## What I checked

1. Reproduced `python scripts/h12_ghost_family_demo.py` and
   `python scripts/h12_cross_validate.py`. Numbers match the verbal claims.
2. Ran the full set of 29 predicate-bearing cases through the cross-validator
   logic (the committed script only tests 10) — all 29 pass on
   `consistent_with`.
3. Detection-power test: mutated `extract_ghost_family` to (a) flip
   `consistent_with[strict-serializable]`, (b) corrupt `forced_versions`.
4. Adversarial value-space test (auto-derivation drops a real candidate).
5. Synthetic-pin attack: pin a candidate that should be SI-rejected;
   check whether `free_versions` lumps it.
6. Synthetic-pin RYOW attack: predicate-read in a tx with a prior write
   to the same key.
7. Aborted-tx skip behavior.
8. Empty-skeleton edge case.
9. `family_size` honesty vs `count_ser_orders` (and the n>6 threshold).
10. Hand-walked the Aphyr-range demo with extra candidate values.
11. Enumeration-budget exhaustion behavior.

All mutations reverted; `git diff HEAD` clean; report is the only new file.

---

## What survives

### S1. Encoder substrate is sound under the API.
On all 29 predicate-bearing corpus cases, `GhostFamily.consistent_with`
matches `classify().per_model` exactly. The full 29 (not just the 10
displayed) PASS — I verified by re-running the cross-val logic over
`pred_cases` (no `[:10]` slice).

### S2. Detection power on `consistent_with` is real.
A one-line mutation flipping any level in `consistent_with` produces
29/29 FAIL in the cross-validator. The cross-validation test does
detect divergence in the level-acceptance map.

### S3. Aphyr-range demo's claimed forced/free is correct under the
encoder.
Hand-walked: T1's insert(1, 75) matches the predicate, so for the
empty result to hold, T1 must commit after T0's snapshot → key 1 is
forced ABSENT at T0's snapshot. T2's insert(2, 200) does *not* match
(200 > 100), so T2 can commit before or after → free `{200, ABSENT}`.
Expanding `value_space` to `{0, 1, 25, 50, 75, 99, 100, 150, 200, 500, None}`
does NOT introduce spurious extra candidates — encoder rejects 25, 50,
75, 99 (predicate-matching, filter), 1, 150, 500 (no write of those
values exists). Forced `(T0, k=0) → 0` is correct (key 0 init, no
writers).

### S4. Aborted txs are correctly skipped.
`_ghost_positions` filters on `obs.aborted.get(tid, False)`. Verified:
an aborted tx with a predicate-read produces zero ghost positions.

### S5. `family_size` is honest.
- Demo Aphyr case: `family_size=3`; running `count_ser_orders` directly
  also returns 3 (cap not reached).
- H11 demo: `family_size=2`; `count_ser_orders` returns 2.
- 7 committed txns: `family_size=None` with the correct skip note.

### S6. The "resolved" sanity case does what it says.
Predicate-read whose result fully covers the matchable set produces no
ghost positions and `is_resolved() = True`.

---

## NEW FINDINGS (not named in the experimenter's 5 limitations)

### F1 (semantic bug, real). `forced_versions[(snapshot_tid, k)]`
mis-labels post-RYOW values as "snapshot of T0".

The synthetic pin is inserted at `op_idx + 1` — i.e. AFTER the
predicate-read in the same tx. Under the encoder's RYOW semantics,
that synthetic read is required to see any of T0's *own* prior writes
or deletes to `key`. So when T0 has a write/delete to the ghost key
*before* the predicate-read, the pin doesn't capture the actual SI/SER
snapshot of T0; it captures the post-RYOW visible value.

Reproduction:

```python
sk = Skeleton([
    Transaction(0, [Op.w(0, 99), Op.pr(('eq', 'v', 999))]),
], n_keys=1)
obs = Observation(skeleton=sk, ..., predicate_reads={(0,1): []})
gf = extract_ghost_family(obs)
# forced_versions[(0, 0)] == 99  ← labeled "snapshot of T0, key 0"
# but the actual SI snapshot of T0 for key 0 is 0 (the init value).
```

The output reads "snapshot of T0, key 0 → 99". The label is misleading:
99 is T0's own RYOW value, not the snapshot. The conceptual notion the
API is trying to expose ("the value visible to T0 at its read snapshot")
is exactly what is *not* being captured here.

The Aphyr-range demo dodges this because the predicate-read is at
op 0 in T0, with no prior writes to the ghost keys. The H11 demo also
dodges it (the predicate-read is at op 0 in T0; T0's later w(0, 1)
is to key 0, but the only ghost key is k=1, which T0 does not touch
before the predicate-read). The bug is latent on the demos and would
trip on histories with intra-tx writes preceding a predicate-read.

**Severity: medium.** The encoder is sound; the bug is in API
labeling/semantics. Fix: pin synthetic read at `op_idx`, not `op_idx+1`,
*or* explicitly document `forced_versions[(snapshot_tid, k)]` as
"value visible at the predicate-read position, including RYOW", not "at
the snapshot."

### F2 (semantic bug, real). `free_versions` lumps per-level information
in a way that produces materially misleading outputs.

The experimenter's named limitation #2 acknowledges level-lumping at the
candidate granularity. But the impact is more severe than the limitation
admits.

Reproduction:

```python
# T0 reads key 0 → 5 explicitly, then predicate-reads, then nothing.
# T1 writes (0, 5) before T0; T2 writes (0, 8) after T0.
sk = Skeleton([
    Transaction(0, [Op.r(0), Op.pr(('eq', 'v', 80))]),
    Transaction(1, [Op.w(0, 5), Op.insert(1, 50)]),
    Transaction(2, [Op.w(0, 8), Op.w(1, 80)]),
], n_keys=1)
obs = Observation(..., reads={(0,0): 5}, predicate_reads={(0,1): []}, ...)
gf = extract_ghost_family(obs)
# Output:
#   free (T0, k=0) -> {0, 5, 8}
#   consistent_with: PASS strict-serializable, ..., PASS read-committed
```

`obs.reads[(0, 0)] = 5` — T0 explicitly read key 0 = 5. Per-candidate
detail (which the API discards into `free_versions`):
- cand=0: only RC accepts (T0 reading 5 then 0 violates SI/SER).
- cand=5: all four levels accept (consistent with snapshot).
- cand=8: only RC accepts.

The user looking at `consistent_with: PASS strict-serializable` AND
`free (T0, k=0) → {0, 5, 8}` will naturally infer "at SER, the ghost
could be 0, 5, or 8." That inference is wrong: at SER (and SI),
`(T0, k=0)` is forced to 5.

The named limitation #2 says "level signal preserved in `consistent_with`
but not per-candidate detail." That phrasing understates: `consistent_with`
is a per-OBSERVATION level map, not a per-candidate level map. The two
maps cannot recover the per-candidate-per-level decomposition.

**Severity: medium-high.** This is the "strictly more informative than
Elle" claim's main weakness. The extra information emitted is genuinely
ambiguous between "free at SER" and "free only at RC" — a reader cannot
tell which without re-running the encoder.

Fix: either change `free_versions` value type to
`dict[level → set[candidate]]`, or restrict candidate consistency to
the strongest-level-accepted-by-base-obs (probably the right semantic).

### F3 (artifact gap, real but minor). The committed cross-validation
script tests 10 cases, not 29.

`scripts/h12_cross_validate.py:48`: `selected = pred_cases[:10]`. The
script header reports "Found 29 predicate-bearing cases" but the actual
PASS/FAIL summary is `10/10`. The verbal claim "29/29 across all
predicate-bearing cases" is true (I verified by removing the slice and
running the full set), but the committed artifact only demonstrates
10/29.

**Severity: low.** Easy fix — drop the slice. But it means a reader
running the script gets a smaller-than-claimed validation by default.

### F4 (robustness, low). `extract_ghost_family` raises Z3Exception on
empty skeleton.

```python
sk = Skeleton([], n_keys=0)
obs = Observation(skeleton=sk, ...)
extract_ghost_family(obs)
# Z3Exception: At least one of the arguments must be a Z3 expression
```

A degenerate input (no transactions at all) explodes inside the
encoder rather than returning a trivial empty `GhostFamily`. Probably
not in scope, but worth a one-line guard.

### F5 (robustness, low). Budget-exhausted ghost positions vanish.

When `enumeration_budget` is reached mid-position, the partial result is
discarded (only "0 consistent candidates" is recorded as a note) and
the position appears in NEITHER `forced_versions` NOR `free_versions`.
A consumer iterating `gf.forced_versions.keys() | gf.free_versions.keys()`
will silently miss those positions. The note flags it, but the data
disappears.

**Severity: low.** Acknowledged by the budget-truncation note;
documenting the data-disappearance contract would help consumers.

---

## On the experimenter's named limitations

| # | Limitation | Empirical status |
|---|---|---|
| 1 | Bounded enumeration ≠ symbolic free-set; auto-derivation is heuristic | Holds — encoder soundly rejects unwritten values within the corpus, so widening the value-space did not surface false-frees. The "auto-derivation drops a value" attack failed: any actually-consistent value would have to come from somewhere observable (write, predicate constant, observed value), and auto-derivation walks all four. The honest limitation is that for SCALE-out histories with values flowing through paths the auto-deriver doesn't walk (none in this codebase), this would matter. Within the corpus, it doesn't. |
| 2 | Per-candidate consistency lumps levels | Holds, but understated — see F2 above. |
| 3 | Synthetic point-read pinning may interact with snapshot semantics | Holds — and F1 is a concrete instance of this that the named limitation doesn't articulate (the RYOW-labeling issue). |
| 4 | `family_size` is SER-projected only | Holds and honest. Verified count agrees with `count_ser_orders` on demo cases. |
| 5 | H11 demo doesn't expose A-vs-B as free | Holds. The bounded-value enumeration provably can't see commit-order freedom; this is a fundamental property of the approach. |

---

## Soundness summary

- **Encoder substrate (consistent_with):** 29/29 corpus agree; mutation
  detection works; no soundness regression introduced by the API layer.
- **Forced/free decomposition:** sound for the demos as-presented but
  **mis-labels values when the predicate-read tx has prior writes to the
  ghost key (F1)**, and **emits per-candidate freedom that conflates
  RC-only freedom with SER-allowed freedom (F2)**. Neither is a
  soundness break in the encoder; both are semantic problems in the
  API surface.
- **Family-size honesty:** verified.
- **Coverage of named limitations:** all five hold; F1 is a sharper
  instance of #3 that the experimenter did not articulate.

---

## Recommendation

**Do not validate as "defensibly supported within scope" without
addressing F1 (mislabeling) and F2 (per-candidate level lumping).**

F3 (the `[:10]` slice) is a one-line fix and should be cleaned up before
the artifact is held up as "29/29 cross-validated."

F1 and F2 are not encoder bugs — they're API-surface semantic issues that
either need clearer documentation OR a structural change to the
`GhostFamily` shape (per-level forced/free maps, or pin position fix).
The H12 hypothesis claim "strictly more informative than Elle's verdict"
is technically true (more bits emitted) but the bits are misleadingly
labeled in two distinct ways. Without fixing or honestly documenting,
a reader of the API will draw wrong conclusions about what the family
allows at each level.

If the researcher wants to keep H12 as Phase 2 R1 closed, they should
either (a) tighten `free_versions` semantics to per-level OR
(b) add explicit caveats in the API docstring + summarize() output that
free/forced are the *union over levels* of consistent candidates,
not per-level decompositions, AND that the position is "post-RYOW"
not "snapshot."

---

## Verification ledger

- 29/29 cross-val on full corpus: confirmed (running script logic without
  the `[:10]` slice).
- F1 reproducer: confirmed; `forced_versions[(0, 0)] == 99` for the
  prior-write case.
- F2 reproducer: confirmed via direct call to `_candidate_is_consistent`
  on each candidate; per-level disagreement matches the lumping claim.
- F3: confirmed by reading the script (line 48).
- F4: confirmed by direct invocation.
- F5: confirmed via `enumeration_budget=1` test.
- `git diff HEAD` post-investigation: clean (only this report added).
