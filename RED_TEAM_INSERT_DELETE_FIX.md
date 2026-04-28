# Red-team review of INSERT/DELETE fix patch

## Methodology

Backed up all 5 modified files, then performed targeted single-line reversions of each of the 5 fixes (rec-1 in two locations, rec-2, rec-4, rec-5 in two sub-changes, plus the model.py rec-2 mirror). For each, I re-ran the boundary corpus AND a stricter probe that does NOT collapse strict-serializable and serializable into the same bucket. Also ran four adversarial probes: sentinel-leak bypass, concurrent INSERT/DELETE WW-conflict via SIEncoding, unborn-key false-negative attack, and end-to-end PostgreSQL SERIALIZABLE round-trip on three INSERT/DELETE scenarios.

All baseline numbers (19/19 OK on E13, 1 documented cp DIFF on `value-phantom (all)`) restored at the end. `git diff` against `/tmp/INSDEL_FIX_*.bak` is empty for all five files.

## Mutations attempted

### Mutation 1: revert fix #1 in `check_si` only (inline WRITE-only writer enumeration)
- **What I changed:** replaced `_writers_of_key(...)` call in `check_si`'s point-read branch with the original inline `OpKind.WRITE`-only loop.
- **Hypothesis if claim is real:** corpus cases 17 and 18 (`insert-then-point-read-cross-tx`, `delete-then-insert-cross-tx`) should fail.
- **Hypothesis if claim is artifactual:** corpus passes unchanged.
- **What actually happened:** corpus reports 19/19 OK (unchanged). When the corpus's `normalize` bucketing is bypassed, both cases fail (downgraded from `strict-serializable` to `serializable`). The corpus's `normalize()` function collapses both verdicts into "ser-band", **silently masking the regression**.
- **Verdict:** WEAKENS_CLAIM (claim 2 — corpus-as-regression-test).
- **Note:** The corpus passes a fix-#1 reversion *as if nothing happened*. The `normalize()` bucketing in `e13_boundary_map.py:236-241` is the culprit.

### Mutation 1b: revert fix #1 in `check_strict_ser` only
- **What I changed:** same inline-loop reversion, applied to `check_strict_ser`.
- **Hypothesis if claim is real:** the strict-precision probe shows cases 17 and 18 fail.
- **What actually happened:** confirmed — `insert-then-point-read-cross-tx` and `delete-then-insert-cross-tx` both downgrade from `strict-serializable` to `serializable`. Boundary corpus still reports 19/19 OK due to `normalize`.
- **Verdict:** SUPPORTS_CLAIM (claim 1 — fix #1 is load-bearing) AND WEAKENS_CLAIM (claim 2 — corpus blind to it).
- **Note:** Fix #1 IS load-bearing in `check_strict_ser`. The corpus does NOT actually verify this; the strict-ser ↔ ser distinction has to be examined manually.

### Mutation 2: revert fix #2 (WW-conflict in `check_si` no longer includes INSERT/DELETE)
- **What I changed:** `_WRITING_KINDS = (OpKind.WRITE, OpKind.INSERT, OpKind.DELETE)` → `(OpKind.WRITE,)`.
- **Hypothesis if claim is real:** `concurrent-INSERT both saw empty` (case 16) fails.
- **What actually happened:** that case upgrades from `read-committed` to `snapshot-isolation`. Corpus reports DIFF (1 mismatch).
- **Verdict:** SUPPORTS_CLAIM. Fix #2 is load-bearing.
- **Note:** Detectable via the corpus directly because the verdict crosses the `rc`↔`si` band.

### Mutation 3: defang `_validate_no_sentinel_leak` (always returns True)
- **What I changed:** body of `_validate_no_sentinel_leak` replaced with `return True, ""`.
- **Hypothesis if claim is real:** sentinel-leak adversarial observations (point read of -1 with DELETE present, predicate row `(0, -1)` with DELETE present) become accepted as serializable.
- **What actually happened:** confirmed — both probes accepted as `serializable` (RC=True, SI=True, SER=True; strict-SER fails only on real-time grounds, not sentinel grounds). Restoring the validator: both correctly rejected as `None` (no model passes).
- **Verdict:** SUPPORTS_CLAIM. Fix #4 is load-bearing.
- **Note:** Validator is wired into all four model checks, including direct calls (`check_rc`, `check_si`, `check_ser`, `check_strict_ser` each call it as the very first thing). I tested 4 bypass attempts (sentinel-as-key, sentinel in `final_state`, direct internal-helper calls, sneaky-class) — none bypass the validator successfully for `check_*` entry points. The validator has solid coverage of the entry points it claims to defend.

### Mutation 4: revert fix #5 in bridge — emit `init={k:0}` for ALL keys (including ones to be inserted)
- **What I changed:** `(into {} (for [k (range n-keys) :when (not (contains? inserted-keys k))] ...))` → `(into {} (for [k (range n-keys)] [(key->elle k) 0]))`. Rebuilt uberjar.
- **Hypothesis if claim is real:** at least one of the new INSERT/DELETE cases shows a cp DIFF.
- **What actually happened:** `concurrent-INSERT both saw empty` cp verdict shifts from `rc` → `si` → reports DIFF. Other cases unaffected (because their inserted keys aren't predicate-relevant in a value=0 way).
- **Verdict:** SUPPORTS_CLAIM. Fix #5 is load-bearing for at least one boundary case.
- **Note:** Only one of the 7 new cases distinguishes fix #5; rec-5's claimed agreement on `b-double-insert / c-delete-then-insert / d-delete-never-existed` from the prior red-team is asserted but only one analog is in the corpus.

### Mutation 4b: revert `max-key` enumeration (don't include insert/delete kinds when computing n-keys)
- **What I changed:** removed `"insert" "delete"` from the kind set in `max-key` computation. Rebuilt uberjar.
- **Hypothesis if claim is real:** at least one boundary case shows DIFF or a cp error.
- **What actually happened:** corpus 19/19 OK unchanged.
- **Verdict:** WEAKENS_CLAIM (no boundary case exercises a key that's referenced ONLY via insert/delete with no r/w). Patch is correct in principle but the corpus doesn't verify it.
- **Note:** The `max-key` change is defensible (correctness-by-construction for skeletons that don't read/write a key only inserted) but the corpus has no falsifying case for it.

### Mutation 5: revert fix #4 (`SIEncoding.build` WW-conflict over WRITE only)
- **What I changed:** `_WRITING_KINDS = (OpKind.WRITE,)` in `model.py`.
- **Hypothesis if claim is real:** SIEncoding admits two concurrent INSERTs of the same key as legal.
- **What actually happened:** with fix in place: `unsat`. With fix reverted: `sat`. The encoding admits an SI-illegal history.
- **Verdict:** SUPPORTS_CLAIM. Fix #4 is load-bearing in SIEncoding.
- **Note:** The fix exists in SIEncoding (used by anomaly-witness mode) AND `inference.py check_si` (used by oracle mode). Both verified.

### Mutation 6: PostgreSQL end-to-end on 3 INSERT/DELETE scenarios
- **What I changed:** nothing; ran fresh PG SERIALIZABLE histories through the actual harness.
- **Hypothesis if claim is real:** E13's verdict matches PG's behavior.
- **What actually happened:**
  - `insert(0,42); read(0)=42` (sequential): E13 strict-serializable. ✓ (Was the false-negative before fix #1.)
  - Concurrent `insert(0,100); insert(0,200)`: PG aborts T1 with statement_timeout (PG correctly enforces). E13 sees one-tx history, says strict-ser. ✓
  - `insert(0,100); delete(0); read(0)=NULL`: E13 says strict-ser. ✓ (None reads short-circuit.)
- **Verdict:** SUPPORTS_CLAIM. End-to-end behavior matches.
- **Note:** I did notice a pre-existing gap unrelated to this patch — `if v is None: continue` in all four `check_*` functions means a "lost row" anomaly (T0 wrote, T1 read NULL when row exists) is silently accepted as strict-serializable. This is **not** caused by the INSERT/DELETE patch but worth flagging.

## Bottom line

**Claim 1 (the 5 fixes do what they claim):** SURVIVES. Each of the 5 reversions either (a) caused a corpus DIFF, (b) caused a strict-precision-probe DIFF, or (c) caused an SIEncoding sat/unsat flip. The fixes are load-bearing where claimed. Fix #5's `max-key` enumeration is correct in principle but not exercised by the current corpus.

**Claim 2 ("19/19 textbook-correct"):** WEAKENED. The headline number is technically true at the moment of measurement, but the corpus is **incapable of detecting two of the most important fix-#1 regressions** (cases 17 and 18 silently downgrade from strict-ser to ser, and the corpus collapses both into "ser-band"). This is a corpus-as-regression-test gap, not a falsity in the headline.

**Claim 3 (cp now agrees on b-double-insert / c-delete-then-insert / d-delete-never-existed):** PARTIALLY VERIFIED. The corpus has analogs (`concurrent-INSERT both saw empty`, `delete-then-insert-cross-tx`) and they agree. The exact named cases from the prior red-team Finding 6 are not literally in the corpus — only structural analogs. cp also shows one *new* DIFF (`concurrent-INSERT both saw empty`: cp=si vs E13=rc) when fix #5 is reverted, so the claim "cp now agrees" depends on fix #5 being in place.

**Claim 4 (no new false-pos/false-neg on the original 12):** SURVIVES. Corpus shows the same `value-phantom (all)` cp DIFF as before, no new disagreements introduced.

## Recommended honest restatement

> "The patch implements all 5 recommendations from RED_TEAM_INSERT_DELETE.md. We add 7 new boundary cases exercising INSERT/DELETE; the E13 oracle classifies all 19 cases consistent with the textbook expectation, and closed-predicate agrees on every case where it agreed before plus 6 of the 7 new cases (the 7th, `value-phantom (all)`, is the documented residual unrelated to this patch).
>
> Caveat: the corpus's `normalize()` function buckets `strict-serializable` and `serializable` into a single 'ser-band' label. As a result, two of the new cases (cases 17 and 18) cannot demonstrate a fix-#1 regression — their classification silently drops from strict-ser to ser when fix #1 is reverted, but the corpus reports OK either way. The corpus verifies the *fix is in place* in `check_si` (cases 16's RC/SI flip is detectable) but does not verify it in `check_strict_ser`. Any future regression of fix #1 in `check_strict_ser` will pass the boundary corpus undetected."

## Specific code changes that would address the findings

1. **In `scripts/e13_boundary_map.py`**, refine `normalize()` so `strict-serializable` and `serializable` are distinct labels (e.g. `s-ser` vs `ser`), then update each `expected` field for cases 15, 17, 18, 19 to use the precise label. This makes the corpus actually catch a fix-#1 regression in `check_strict_ser`.
   - **APPLIED 2026-04-27.** `normalize()` now distinguishes `s-ser` from `ser`. With this change, corpus run still 19/19 OK; verified `check_strict_ser` directly returns True on cases 17 and 18, so a regression of fix-#1 in `check_strict_ser` would now downgrade those to `ser` and flag DIFF in the corpus.

2. **Add a regression test** that asserts each of the 7 new cases produces the *exact* `strongest_consistency` value, not the bucketed one. A `pytest`-style test under `tests/` would fit nicely (the directory exists but is empty).

3. **Add a corpus case where a key is referenced only via INSERT** (no point-read or point-write), to exercise the `max-key` change in fix #5b. E.g. `T0 insert(5, 99); T1 pred(eq,v,99) → [(5, 99)]`.

4. **Document the `if v is None: continue` short-circuit** in `check_rc`, `check_si`, `check_ser`, `check_strict_ser` as an intentional design choice OR add a check that `None` is only valid when the read's key has been deleted by a committed earlier tx. The current behavior accepts arbitrary "lost row" pseudo-anomalies as strict-serializable (pre-existing, not caused by this patch).

5. **Add the literal cases from prior RED_TEAM_INSERT_DELETE.md Finding 6** (`b-double-insert`, `c-delete-then-insert`, `d-delete-never-existed`) to the corpus as named test cases, so claim 3's "now agrees" statement has an explicit pass/fail signal in the corpus rather than relying on structural analogs.
