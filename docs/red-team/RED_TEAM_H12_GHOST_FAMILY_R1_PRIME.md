# RED_TEAM_H12_GHOST_FAMILY_R1_PRIME

**Target:** H12 E1' rework — addresses R1 findings F1-F5 on the GhostFamily API.
**Commit:** `972eb0c` on branch `worktree-agent-adff0f56bcafb52bd`.
**Reviewer mode:** hostile, context-free.
**Verdict:** **MOSTLY CLOSED — F1-F5 each have detection-power-verified
regressions and survive adversarial variants. Two new soundness/honesty
gaps surfaced (F2' filter, F5' partial-fill); one stale-docstring bug.**

The five R1 findings are credibly closed. The reproducers from R1 produce
the expected post-fix behavior; each fix is necessary (reverting it makes
the corresponding regression fail); F1's prepend-into-T0 approach holds
across five adversarial variants; the experimenter's documented rejection
of Approach A is empirically correct. Cross-validation 29/29 and
regression 5/5 reproduce literally.

Two genuinely new issues surfaced that the R1' rework did not name:

- **F2' (medium):** the candidate-filter `_candidate_filter` excludes
  predicate-matching values *unconditionally*, but under RC such values
  are legitimate phantoms — `per_level[(tid, k, 'rc')]` therefore omits
  RC-valid ghost candidates.
- **F5' (medium):** `forced_at_level` / `free_at_level` can mis-report
  positions whose enumeration was *partially* truncated. The new
  `unresolved_versions` only catches the all-rejected truncation case;
  partial-fill quietly turns under-counted free positions into
  false-positive forced positions, with only a `notes` entry to flag.

Plus one minor doc-vs-code drift: the `GhostFamily` class docstring
still describes Approach A ("placed in a NEW synthetic transaction"),
contradicting the actual implementation (prepends inside T0).

---

## What I checked

1. Reproduced `python scripts/h12_cross_validate.py` (29/29 PASS),
   `python scripts/h12_regression.py` (5/5 PASS),
   `python scripts/h12_ghost_family_demo.py` (output matches commit msg).
2. **Detection-power per-fix:** reverted each F1-F5 fix individually and
   re-ran the regression. Each reversion produces exactly the
   corresponding regression failure (and only that one in F4/F5; F2's
   reversion also disturbs F1 because OR-of-levels lumps RC-only
   accepts into all levels — see below).
3. **F1 adversarial:** five variants beyond the R1 reproducer (multiple
   prior writes, prior INSERT on insertable key, prior r(0)=v with
   cross-tx writer, prior DELETE, prior write-then-delete).
4. **Approach A empirical rejection:** built the synthetic-tx variant
   and ran on F1 + F2 reproducers. Confirms experimenter's claim — it
   admits candidate=99 on F1 (false-positive) and loses T0's
   own-read constraint on F2.
5. **F2 lattice property:** verified
   `strict-ser ⊆ ser ⊆ snapshot-iso ⊆ rc` for every position in the
   reproducer (vacuously satisfied for the strict-ser-rejecting
   reproducer, but checked in detail).
6. **F2 all-inconsistent:** baseline-rejected obs with `r(0)=999` on
   no-writer key; confirmed all `per_level` empty and position lands in
   `unresolved_versions`.
7. **F4 edge cases:** 1-tx 0-op skeleton, write-only no-pred-read,
   `n_keys=5` empty, all-aborted.
8. **F5 partial-fill:** budget=2 on 4-candidate position where full
   budget yields free={0, 5, 8} — partial yields false-forced=0.
9. **API edge cases:** `forced_at_level('nonsense-level')` returns `{}`
   silently (no exception, no warning).
10. **Stale-doc audit:** GhostFamily class docstring vs implementation.

All mutations reverted; `git diff HEAD` clean (only this report added).

---

## What survives

### S1. Cross-validation 29/29 reproduces literally.

`python scripts/h12_cross_validate.py` ends with `PASS: 29/29 cases agree.`
F3 fix verified at the script level: `selected = pred_cases` (no slice).

### S2. Regression 5/5 reproduces literally.

`python scripts/h12_regression.py` ends with `Regression: 5/5 passed, 0 failed`.

### S3. Detection-power on each fix is real.

| Fix | Mutation | Result |
|---|---|---|
| F1 | revert pin to `op_idx + 1` | F1 test FAILs (`forced=99`); F2-F5 PASS |
| F2 | revert per-level → OR-of-levels (any level accepts → set added to every level) | F2 test FAILs; F1 *also* fails because RC-accept of cand=99 lumps into all levels and free={0,99} contains 0 — defensible secondary effect, isolates the F2 fix's necessity |
| F3 | restore `pred_cases[:10]` slice | F3 test FAILs |
| F4 | remove empty-skeleton guard | F4 test FAILs (Z3Exception) |
| F5 | drop the `unresolved_versions[(snap_tid, key)] = ...` write | F5 test FAILs |

Each fix is necessary; each test catches the expected regression.

### S4. F1 (op_idx=0 pin) holds on five adversarial variants.

| Variant | Expected snapshot value | Got |
|---|---|---|
| `[w(0,99), w(0,5), pr]` (two prior writes) | 0 | `forced=0`, RC also admits 5 (defensible) |
| `[insert(2,99), pr]` on insertable key 2 | ABSENT | `forced=ABSENT` at SER, `{None,99}` at RC |
| `[r(0)=0, pr]` + cross-tx `w(0,7)` | 0 | `forced=0` |
| `[r(0)=7, pr]` + cross-tx `w(0,7)` | 7 (T1 happens-before-T0 in real-time-violating order) | `forced=7` at SER (strict-ser correctly drops because real-time order says T0 starts before T1) |
| `[delete(0), pr]` (prior DELETE) | 0 | `forced=0` |
| `[w(0,99), delete(0), pr]` | 0 | `forced=0` |

The "snapshot is what T0 saw at start" semantics is captured correctly
across own-WRITE, own-WRITE×2, own-INSERT, own-DELETE, own-WRITE+own-DELETE,
and own-READ-with-cross-tx-writer.

### S5. The experimenter's rejection of Approach A is empirically correct.

I built Approach A (separate synthetic tx with overlapping start_ns) and
ran on the F1 reproducer (`[w(0,99), pr]`, empty pred result). Result:

```
candidate=0  → ALL levels PASS
candidate=99 → ALL levels PASS    ← false positive!
candidate=ABSENT → all levels FAIL (key 0 is initially populated)
```

Approach A admits 99 because the synthetic tx is a *different* observer
that could commit AFTER T0 (and therefore see T0's write). This is
exactly the failure mode the rework's commit message describes. On the
F2 reproducer (T0's own r(0)=5), Approach A admits cand=0, 5, AND 8 at
SER — losing the constraint that T0's own read pins the snapshot.

The prepend-inside-T0 approach correctly produces `per_level[(0,0,SER)] = {5}`.

### S6. F2 per-level lattice property holds on the reproducer.

For ghost (T0, k=0) in the F2 reproducer:
- strict-serializable: ∅ (baseline obs fails strict-ser)
- serializable: {5}
- snapshot-isolation: {5}
- read-committed: {0, 5, 8}

`strict-ser ⊆ ser ⊆ snapshot-iso ⊆ rc` is satisfied. `forced_at_level("serializable")`
returns `{(0,0): 5}`; `free_at_level("read-committed")` returns
`{(0,0): {0, 5, 8}}`. Per-level decomposition is sound.

### S7. F4 edge cases are robust.

- 1-tx 0-op skeleton: PASS, `consistent_with` = all True at all levels,
  no ghost positions.
- 1-tx with only writes (no pred-read): PASS, no ghost positions.
- Empty `n_txns=0` with `n_keys=5`: PASS via the F4 guard, returns
  trivial empty GhostFamily without invoking the encoder.
- All-aborted: PASS, no ghost positions (aborted txs filtered).

### S8. F5 fully-truncated case surfaces correctly.

With `budget=1` on a skeleton with 5 ghost positions, all 5 positions
appear in either `forced_versions`, `free_versions`, or
`unresolved_versions`; the total accounted-for set always equals the
ghost count. The "0 consistent candidates" reason is distinct from the
"budget reached before any candidate accepted" reason, so callers can
discriminate the two.

### S9. `forced_at_level` / `free_at_level` API edges are sane.

- `forced_at_level("nonsense-level")` → `{}` (no exception).
- Position with `per_level[lvl] == ∅` for every lvl → not in either
  return.
- Position with `len(per_level[lvl]) == 1` → in `forced_at_level(lvl)`,
  not in `free_at_level(lvl)`. Mutually exclusive.

---

## NEW FINDINGS (not named in the rework's R1 closure)

### F2' (medium). `_candidate_filter` excludes RC-valid phantom candidates from `per_level`.

Code:

```python
def _candidate_filter(predicate, k, candidate):
    if candidate is ABSENT:
        return True
    return not predicate_matches(predicate, k, candidate)
```

The function returns `False` for any candidate that *matches the
predicate*, on the rationale that "if it matched, the row would be
observed" — true under SER/SI but **NOT under RC**, where predicate
reads are allowed to phantom-miss. The candidate is then never tested
against the encoder.

Concrete probe: skeleton `T0=[pr(range, v, 50, 100)=[]], T1=[insert(1,75)]`.
Direct call to `classify` with the ghost (T0, k=1) pinned to `candidate=75`
(a value matching the range predicate) returns:

```
{'strict-serializable': False, 'serializable': False,
 'snapshot-isolation': False, 'read-committed': True}
```

So the encoder *does* accept 75 at RC (phantom-miss is RC-permitted). But
`per_level[(0, 1, "read-committed")]` from `extract_ghost_family` is
`{None}` only — 75 is filtered out before reaching the encoder.

The `_candidate_filter` docstring even says

> But we still test it through the encoder to confirm: if the encoder
> rejects, that's a soundness sanity check; if it accepts, that's a flag
> worth reporting.

— which describes intended behavior, but the function returns `False`
instead of testing. The code and the docstring disagree.

**Impact.** A user of `gf.per_level[(*,*,"read-committed")]` gets a strict
under-count of RC-valid ghost candidates. On the H12 demo Aphyr-range
case, RC does not surface 200 as a free ghost on key 2 even though the
encoder would accept it. This is a per-level honesty gap inherited from
R1 (the original API filtered too), but R1' explicitly promotes
`per_level` as the level-discriminator — making the gap more visible.

**Severity: medium.** Tightens "free under RC" to a strict subset of
the encoder's actual RC-acceptance. Not a soundness break but a
silent-undercount that contradicts the per_level docstring. Fix
options: (a) make the filter level-aware (only apply to SER/SI; let RC
test phantom candidates), or (b) drop the filter and let the encoder
decide.

### F5' (medium). Partial-fill truncation produces false-positive forced.

The F5 fix surfaces fully-truncated positions (0 candidates accepted)
in `unresolved_versions`. But when the budget exhausts *after* some
candidates are accepted, leaving others untested, the position is
treated as fully-resolved and routed to `forced_versions` /
`free_versions` based on the truncated-prefix data only. The note flags
this, but `forced_at_level` / `free_at_level` do not consult notes.

Concrete probe: skeleton
`T0=[pr(eq,v,999)=[]], T1=[w(0,5)], T2=[w(0,8)]`, value-space
`{0, 5, 8, ABSENT}`.

| Budget | `forced_at_level("serializable")` | Truth (full budget) |
|---|---|---|
| 50 | `{}` | `{}` |
| 50 | `free_at_level("serializable") = {(0,0): {0,5,8}}` | (correct) |
| 2  | `{(0,0): 0}` (false-forced) | should be `{}` |
| 2  | `free_at_level("serializable") = {}` | should be `{(0,0): {0,5,8}}` |

A consumer asking "what's forced at SER under this analysis?" gets a
*different answer* depending on budget — and the lower-budget answer is
**affirmative** about a forced value that the higher-budget answer
classifies as free. The notes string "per-level results may
under-count freedom" is present, but a programmatic consumer reading
`forced_at_level` will not see it.

**Severity: medium.** The R1 finding F5 was about *vanishing* positions
under budget exhaustion. The R1' fix surfaces the all-rejected case but
introduces (or preserves) a quieter case of partial-fill mis-attribution
of forced/free roles. Fix options: (a) record an
`incomplete: dict[(snap_tid, k), str]` flag for any position whose
enumeration was truncated and gate `forced_at_level` /
`free_at_level` on that flag; (b) when truncation occurs after partial
fills, route the position to `unresolved_versions` even if some
candidates accepted (more conservative).

### F6' (low). Stale class docstring describes Approach A, not the implementation.

`src/jepsen_smt/ghost_family.py:116-118`:

> Per the F1 fix (R1 finding F1), the synthetic pin is now placed in a
> NEW synthetic transaction whose start_ns matches the snapshot tx's,
> so RYOW-from-prior-writes-in-snapshot-tx no longer mislabels the
> ghost value.

This describes Approach A — explicitly rejected and replaced. The
function-level docstring on `_modify_observation_with_ghost_pin`
correctly describes the actual implementation (prepend at op_idx=0
inside snapshot_tid). The two descriptions contradict; a reader of the
class docstring will form a wrong mental model.

**Severity: low.** Doc-vs-code drift; one paragraph to fix. Worth
catching before E2 imports the API.

### F7' (low). `forced_at_level` / `free_at_level` silently accept nonsense level names.

`gf.forced_at_level("nonsensical")` returns `{}` rather than raising.
A reader who typos a level name gets an empty result and may think
"no positions forced at this level" rather than "I asked the wrong
question." Minor API hygiene.

**Severity: low.** Defensible (Python idiom for missing keys), but a
strict-mode validator would help.

---

## On the rework's R1-closure claims

| Finding | Claim | Empirical status |
|---|---|---|
| F1 | pin at op_idx=0; reproducer post-fix forced=0 (was 99) | **Closed.** Post-fix `forced=0`; pre-fix `forced=99` confirmed via mutation; five adversarial variants pass. Approach A's rejection is empirically correct. |
| F2 | per_level dict + forced_at_level / free_at_level helpers; lattice-respecting decomposition | **Closed at the per-position level.** Lattice property holds. Per-level decomposition is sound on the reproducer and on adversarial cases. **F2'** (filter omits RC phantoms) is an inherited honesty gap that R1' didn't touch. |
| F3 | drop `[:10]` slice; full 29 cross-validated | **Closed.** Script runs full 29; `[:10]` no longer present. |
| F4 | empty skeleton returns trivial GhostFamily | **Closed.** All four edge variants (1-tx-0-op, write-only, n_txns=0 with n_keys, all-aborted) handled. |
| F5 | `unresolved_versions` surfaces budget-exhausted | **Partially closed.** Fully-rejected truncation is captured. **F5'** (partial-fill mis-attributes to forced) is a new gap. |

---

## Soundness summary

- **Encoder substrate (`consistent_with`):** still 29/29; no regression
  introduced by the API restructure.
- **F1 fix (op_idx=0 pin):** sound across own-WRITE, own-INSERT,
  own-DELETE, own-write-then-delete, own-read-with-cross-tx, two-write
  cases. Approach A would not have been sound.
- **F2 fix (per_level + helpers):** sound where tested; lattice
  property holds. *Caveat:* per_level is filtered by `_candidate_filter`
  before encoder testing, so RC-valid phantoms are silently omitted
  (F2').
- **F4 fix (empty-skeleton guard):** robust on all four degenerate
  variants tried.
- **F5 fix (unresolved_versions for full truncation):** sound for the
  all-rejected case. *Caveat:* partial-fill truncation can yield
  false-positive forced values via `forced_at_level` (F5'). The
  fully-resolved consumer iterating
  `forced_versions ∪ free_versions ∪ unresolved_versions` correctly
  accounts for every ghost, but the per-level helpers do not gate on
  truncation status.

---

## Recommendation

**Validate the R1 closure on F1, F3, F4 outright.** F2 and F5 are
mostly closed but have new sharp instances:

- For F2': either drop `_candidate_filter` (let the encoder be the
  arbiter) or make it level-aware (don't filter RC). The current code
  contradicts its own docstring and silently undercounts RC freedom
  even at the per_level granularity that F2 was supposed to expose.

- For F5': add a per-position truncation flag and have `forced_at_level`
  / `free_at_level` either route truncated positions to `unresolved`
  or annotate the returned values. The current `notes` string is good
  for human readers but invisible to programmatic consumers.

- For F6': fix the GhostFamily class docstring (one paragraph,
  contradicts the implementation it describes).

For E2's awareness:
- The "report level = strongest passing level" semantics is
  documented in code but easy to miss; a downstream analysis assuming
  `forced_versions` is "globally forced" will silently get
  level-strongest-only results.
- `_candidate_filter` is the silent gatekeeper between value-space and
  encoder; any analysis relying on `per_level` as a true per-level
  view should be aware that predicate-matching values are
  pre-excluded regardless of level.

The R1 → R1' transition is a real improvement; the encoder substrate
is unchanged and sound; the API surface is materially better
documented. The two new findings are sharper instances of the
limitations the rework already names ("level signal preserved per-level"
should also include RC phantoms; "budget-exhausted positions surface
in unresolved_versions" should also include partial-truncation).

---

## Verification ledger

- 29/29 cross-validation: confirmed via direct script run.
- 5/5 regression: confirmed.
- F1-F5 detection-power per-fix: confirmed (one mutation per fix; each
  flips exactly the targeted test, with F2's mutation having a
  defensible secondary effect on F1).
- F1 adversarial variants (5): all PASS post-fix.
- Approach A empirical rejection: confirmed (cand=99 admitted, cand=0/5/8
  all admitted on F2 obs).
- F2 lattice property: confirmed via direct check on `per_level`.
- F2' RC-phantom filter gap: confirmed via direct
  `_modify_observation_with_ghost_pin` + `classify` call (cand=75 →
  RC PASS, but excluded from `per_level`).
- F5' partial-fill mis-attribution: confirmed via budget=2 vs budget=50
  comparison on the same obs (`forced_at_level("serializable")`
  diverges).
- F6' stale docstring: confirmed by reading lines 116-118 against
  lines 374-405.
- `git diff HEAD` post-investigation: clean (only this report added).
