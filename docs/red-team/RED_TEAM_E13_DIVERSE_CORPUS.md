# Red-team review of E13 vs Elle (full predicate language) head-to-head corpus

## Methodology

Re-ran `scripts/e13_boundary_map.py` and `scripts/e13_diverse_corpus.py`
clean to baseline the headline numbers, then mutated `inference.py` /
the corpus generator while observing whether headline claims survived.
After every mutation, restored from `/tmp/inference.py.bak` and verified
`diff` returned empty. Final post-attack run of `e13_boundary_map.py`
re-produced the same 26-case table.

Mutations targeted: (a) the load-bearing-ness of the two patches under
review (lost-row encoding + DELETE-pred-absence fix), (b) too-eager
behavior of those encodings, (c) seed-stability of the diverse corpus,
(d) directionality (E13 ever weaker than cp?), (e) corpus diversity
methodology, (f) Hermitage-style anomalies through the real PG harness,
(g) edge-case predicates and mixed shapes the corpus generator skips.

## Mutations attempted

### M1 — Revert the RC absent-key fix to `if v is None: continue`
Boundary case 20 (lost-row) flipped from `(none)` → `rc`.
Strict-SER, SER, SI still rejected the same case independently because
they re-derive the absent-key constraint through the model encoding.
**Verdict on RC layer: load-bearing.** RESTORED.

### M2 — Revert the DELETE-pred-absence fix in SI / SER / strict-SER
Replaced
`is_delete = (w_val == DELETE_SENTINEL); if not is_delete and predicate_matches(...): continue`
with the pre-fix `if predicate_matches(...): continue`.
Boundary case 26 (`S2-shape DELETE pred=all sequential`) flipped
from `s-ser` → `rc`. Notes confirmed: `predicate_read in tx 2 op 0:
key 0 not in result but every reachable value matches the predicate
(SI / SER / strict-SER)`.
**Verdict: load-bearing.** RESTORED.

### M3 — Too-eager probe: T0 reads NULL, T1 deletes the same key after
Hand-built obs: T0:r(0)=NULL committed at ts=1; T1:delete(0) committed at
ts=3. Real-time forces T0<T1. E13 said: RC=True, SI=True, SER=True,
strict-SER=False. classify -> `serializable`. Strict-SER catches the
real-time violation; weaker levels accept (correctly, by reorder).
**Verdict: encoding is not too eager — strict-SER is the safety net.**
Subtest where I added a DELETE of an *unrelated* key while the
read-key remained un-deleted: E13 still classified `(none)`. The
absence-justifying DELETE check is correctly key-specific.

### M4 — Seed stability of the diverse corpus
Ran `e13_diverse_corpus.py` at seeds 0, 1, 42, 100, 12345.

| seed | total disagreements | shapes hit |
|------|---------------------|------------|
|  0   | 7 | S1 (write,:all) + S7 (×6 preds) |
|  1   | 7 | S1 (write,:all) + S7 (×6 preds) |
|  42  | 6 | S7 only (×6 preds) |
| 100  | 7 | S1 (write,:all) + S7 (×6 preds) |
| 12345| 6 | S7 only (×6 preds) |

The DISAGREEMENT TYPE is identical across all seeds (E13=rc, cp=s-ser,
value-phantom-pattern). But the COUNT is seed-dependent: 6 or 7. The
extra disagreement at seeds 0/1/100 comes from S1's RNG happening to
roll `write_kind='write'` AND iterating `pred=:all`, which produces
the same observation as S7's hardcoded shape.
**Headline claim "6 instances" is seed-42-specific. Type stability
holds. Numeric count does not.**

### M5 — Directionality: is E13 ever weaker than cp?
Ran 5 hand-built shapes (insert phantom, predicate write-skew G2-item,
point write-skew Hermitage A5B, fractured-read A5A, dirty-read
aborted-tx-value-observed) through both checkers. E13 and cp agreed
on classification for all 5. On dirty-read, E13 said `(none)` while
cp said `strict-serializable` — E13 strictly STRICTER. Cross-checked
all 480 records (5 seeds × 96 histories) of the diverse corpus: E13
is *never* weaker than cp.
**No example found where cp catches an anomaly E13 misses.**

### M6 — Corpus diversity methodology audit
Counted distinct skeleton signatures across the 48 (shape × pred)
pairs at three seeds. Result: 38–39 distinct skeletons, 9–10 are
duplicates produced by the same shape function ignoring its `pred`
argument.

- S7 hardcodes `Op.pr(('all',))` and ignores the iterated `pred`,
  collapsing 6 cells of the matrix into 1 unique skeleton.
- At seeds where S1's rng rolls `write_kind='write'`, S1 with
  `pred=:all` collides with S7's skeleton, dropping distinct count
  to 38.

The headline frame "8 shapes × 6 predicates × 2 isolation levels = 96
distinct histories" overstates by ~20%. True distinct count is
~76–80 histories at any given seed.
**Methodology framing is mildly inflated but not artifactual.**

### M7 — `neq,v,0` triggers the same DELETE bug as `:all`
Verified: `predicate_matches(('neq','v',0), k, -1)` returns True
because `-1 != 0`. So a DELETE_SENTINEL also "matches" `neq,v,0`.
The DELETE-pred-absence fix is NEEDED for `neq,v,0` and `:all` (the
two predicates whose semantics happen to include DELETE_SENTINEL=-1).
Hand-built: T0:w(0,100); T1:pr(neq,v,0)=[(0,100)]; T2:delete(0);
T3:pr(neq,v,0)=[]. classify -> `strict-serializable` (correct).
**Confirms the fix is necessary, not just a `:all`-specific kludge.**

### M8 — Real Hermitage A5B through PG harness
Ran T0:r(0),r(1),w(0,100); T1:r(0),r(1),w(1,100), interleaved, on
PG-RR and PG-RC. Both produced reads `{(0,0):0, (1,0):0, (0,1):0,
(1,1):0}` and committed both txs. All three checkers (E13, cp,
rw-register) classified each as `snapshot-isolation`. No anomaly was
manifested by the SUT (PG aborts the conflict before this schedule
forces the dangerous interleaving on RR; RC behaves identically here
because the writes don't overlap on the same key in the schedule).
**No surprise; harness is fidelitous.**

### M9 — Mixed-shape adversarial cases
Hand-built 6 shapes the corpus generator skips: (A) RYOW INSERT under
predicate, (B) write+delete+pred RYOW, (C) predicate-on-key
`(eq,k,3)`, (D) chained different predicates in same tx, (E) edge
predicate `eq,v,0`, (F) range `[50,50]`. E13 and cp agree on every
supported case; rw-register uniformly says s-ser. cp returned
`unsupp` for case D (chained different predicates) — `cp` appears to
mark the whole observation unsupported when a tx has multiple distinct
predicate types, even though each predicate individually is in cp's
language.
**No new disagreement type surfaced.** A minor cp behavior worth
flagging: chained predicates in one tx → unsupp, even when each
predicate is supported individually.

### M10 — Display bug in `e13_diverse_corpus.py`
Line 272: `f"iso={d['iso'][:2]:2s}"` — both "REPEATABLE READ" and
"READ COMMITTED" truncate to "RE", making the disagreement printout
ambiguous about isolation. The actual JSONL records distinguish them
correctly. This is cosmetic but makes the printout misleading: a
reader could mistake the 6 disagreements as occurring at REPEATABLE
READ. Only verified via JSONL that they're ALL at READ COMMITTED.
**Headline 2 (PG-RR has zero phantoms) holds — but the script's own
printout makes it look like the opposite at first glance.**

## Bottom line

**Verdict: WEAKENS_CONCLUSION on Headline 1; SUPPORTS_CONCLUSION on
Headlines 2–6.**

The two patches under review are real, load-bearing, and correctly
scoped:
- Lost-row encoding fix (M1) is necessary to reject case 20.
- DELETE-pred-absence fix (M2, M7) is necessary to accept case 26
  and structurally analogous histories under `:all` and `neq,v,0`.
- Neither encoding is too eager (M3): hand-built absence-without-DELETE
  histories are correctly rejected; DELETE of unrelated key does not
  spuriously justify absence; strict-SER catches real-time violations
  that weaker layers would otherwise miss.
- E13 is never weaker than cp across 480+ histories (M5).

The methodology framing has two cracks worth restating:
1. **"6 instances" is seed-42-specific.** Half the seeds I tested
   (0, 1, 100) produce 7 disagreements, not 6, due to S1's RNG
   collision with S7. The DISAGREEMENT TYPE is stable; the count is
   not. Re-stating as "exactly one disagreement type, 6–7 instances
   depending on which `write_kind` S1 rolls" would be honest.
2. **"96 distinct histories" overstates by ~20%.** True distinct
   skeleton count is 38–39 per seed (×2 iso = 76–80 histories).
   S7 alone collapses 6 cells of the matrix into 1 skeleton.
   Re-stating as "78 distinct histories from 8 shape generators
   driven by 6 predicates" would be honest.
3. **Display bug (M10)** makes "iso=RE" ambiguous in the script's
   own report; the JSONL is correct but the printout misleads.

Headlines 4 (lost-row), 5 (boundary 26/26), 6 (scoreboard) are tight
and survive every attack I ran. Headline 3 (PG-RC: 19/48 phantoms,
14 RC + 6 disagreements out of 35 supported, 13 unsupported) is
seed-42-specific in the same way as Headline 1 — at seed 1/100, the
disagreement count rises to 7 and the supported-count math shifts
slightly, but the qualitative shape holds.

## Recommended honest restatement

> **E13 vs closed-predicate, supported subset:** across the diverse
> corpus, the only E13-vs-cp disagreement type that surfaces is the
> documented value-phantom (T1 writes a value matching predicate-`:all`
> and the membership view doesn't change). Count varies 6–7 per seed
> depending on which write_kind shape S1 happens to draw. Across 5
> seeds and ~480 histories, no other disagreement type was found and
> E13 is never weaker than cp.
>
> The corpus enumerates 38–39 distinct skeletons per seed (8 shape
> generators × 6 predicates collapses to ~38 because S7 hardcodes
> `:all` and S1 sometimes draws the same shape).
>
> PG-RR (SI): 0/48 phantoms detected by either checker.
> PG-RC: 16–19 phantoms detected by E13; cp detects ~13 in its
> supported subset; ~13 cp-unsupported predicates (neq, gt, lt, range)
> where E13 alone gives a verdict.
>
> Boundary corpus: 26/26 E13-correct; cp 17/19 textbook-correct on its
> supported subset (1 documented value-phantom, 1 lost-row); rw-register
> 9/26 by being predicate-blind.

## Specific code changes that would address findings

1. **Fix `shape_S7` to actually use `pred`.** Currently:
   ```py
   def shape_S7(rng, pred):
       sk = Skeleton([
           Transaction(0, [Op.pr(('all',)), Op.pr(('all',))]),
           ...
   ```
   should be:
   ```py
   def shape_S7(rng, pred):
       sk = Skeleton([
           Transaction(0, [Op.pr(pred), Op.pr(pred)]),
           ...
   ```
   That makes S7's "force value-phantom" actually depend on the
   predicate iteration. This eliminates the 6-cell collapse.

2. **Skip S1 when `pred=:all` and rolled `write_kind='write'`,**
   or detect-and-warn duplicate skeletons in the corpus loop. Even
   easier: enumerate S1's three write_kinds deterministically rather
   than via `rng.choice`, eliminating seed-dependence.

3. **Fix the display truncation in `e13_diverse_corpus.py`:**
   ```py
   iso_short = "RR" if c["iso"] == "REPEATABLE READ" else "RC"
   ```
   `iso[:2]` collides on "RE" for both.

4. **Add to `e13_boundary_map.py`** a `neq,v,0` analogue of case 26
   (multi-reader DELETE phantom under `neq,v,0`). The fix in M2 is
   load-bearing for `neq,v,0` too, but the boundary corpus only
   covers `:all`. A regression that re-broke the `neq` path
   specifically would not be caught.

5. **Document case D's cp behavior** (chained different predicates
   in one tx → cp returns unsupp). Either as a note in the corpus,
   or as a known cp limitation. Currently silent.

6. **Cross-seed CI**: the corpus methodology is robust across seeds
   on TYPE but fragile on COUNT. Either pin a single seed in claims,
   or run multiple seeds and report a range. The current STATUS/
   FINDINGS write-ups silently use seed=42 only.
