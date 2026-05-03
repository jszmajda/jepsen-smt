# Red-team review of H10 bridge faithfulness — Round 3 cleanup

**Reviewing commit:** `295b490` (worktree
`agent-add1bb84f573cc92f`), diffed against R2 baseline `4ddc6d3`.
**Claim under review:** R3 closes the three R2 framing gaps (F1
regression-guard, F3 harness validation, F4 honest restatement) plus
the F5b stale comment, and the 12/12 audit + R2 probes still hold.

## Methodology

1. Verified `git status` clean at `295b490` and recorded source md5s:
   - `classify.clj`: `f2ca00ec8c941967eebaf7cd0dd6fcd5`.
   - `probe4.clj`: `70aaa3a92bd1e0aa004670d4c2bcf3b6`.
2. Rebuilt JAR from un-mutated source.
3. Reproduced full R3 evidence chain:
   - `python3 scripts/h10_bridge_audit/lint_translate_predicate.py`
     → `OK: ... ['all', 'eq', 'in_set', 'range']` (exit 0).
   - `python3 scripts/h10_bridge_audit/test_predicate_reads_validation.py`
     → 6/6 PASS.
   - `python3 scripts/h10_bridge_audit/run_bridge.py` →
     `bridge_verdicts.json`.
   - `lein run handcrafted_verdicts.json` (in `scripts/h10_bridge_audit`)
     → `handcrafted_verdicts.json`.
   - `python3 scripts/h10_bridge_audit/compare.py` → 0/12 divergences.
   - `lein run -m probe4 probes4_results.json` → 5/5 `match=true`.
   - All produced files **byte-identical** to committed
     `bridge_verdicts.json`, `handcrafted_verdicts.json`,
     `probes4_results.json` (`git diff` clean).
4. Mutation tests against the R3 cleanup:
   - **MA**: orphan `cond` arm in `translate-predicate` (`(= (first
     pred-json) "lt")` arm, no docstring entry) — **lint catches as
     `DOC_GAP`** (exit 1). Restored.
   - **MB**: re-add `[:mod m t]` to docstring without arm — **lint
     catches as `DOCSTRING_LIE`** (exit 1). Restored.
   - **MC**: M2-class — `mod` listed in docstring AND a swapped-args
     `mod` arm in code — **lint NOT triggered** (correct, by design,
     per its docstring). Restored.
   - **MD**: orphan arm dispatched via `(= (nth pred-json 0) "name")`
     instead of `(first pred-json)` — **lint NOT triggered** (regex
     evasion path; not by design). Restored.
   - **ME**: change `probe-f4-short-same-kv-collision`'s expected
     ex-type to a wrong string — probe records `match=false` in
     output JSON and prints it, **but `lein run -m probe4` still
     exits 0**. Restored.
5. Hand-coded probes (in `/tmp`, removed before exit) to independently
   verify cp's behavior on:
   - cross-tx `[:insert :k0 1]` × 2 (both `:strict-serializable`,
     no anomalies; matches f5b probe).
   - same-tx `[:insert :k0 1] [:insert :k0 2]` (`:strict-serializable`).
   - same-tx `[:insert :k0 1] [:insert :k0 1]` (SAME value)
     (`:strict-serializable`, **no exception**).
   - cross-tx `[:w :k0 1]` × 2 → throws
     `:elle.closed-predicate/multiple-writes-of-same-value`.
   - same-tx `[:w :k0 1] [:w :k0 1]` → `{:valid? true}`, **no exception**.
   - cross-tx `[:insert :k0 1]; [:delete :k0]; [:insert :k0 1]` →
     throws.
   - cross-tx where one tx fails (`:fail`) and one ok with same value
     → no exception (only committed txs count).
6. Probed F3 validation edge cases via standalone Python scripts:
   - aborted-tx with no pr entry, default `validate=True` → raises.
   - aborted-tx with explicit `[]` entry → passes.
   - wrong key TYPE (string `"0/0"` instead of tuple `(0, 0)`) → raises.
   - 3-tuple key `(0, 0, 0)` → raises.
   - extra spurious entry (e.g. `(5, 99)` with no matching pr op) →
     **silently dropped** (no raise; one-directional validation).

## Mutation results

| Mutation | Predicted catch | Actual outcome | Verdict |
|----------|-----------------|----------------|---------|
| MA: orphan cond arm `lt`, doc untouched | lint DOC_GAP | DOC_GAP, exit 1 | **CAUGHT** |
| MB: docstring lie `[:mod m t]`, no arm | lint DOCSTRING_LIE | DOCSTRING_LIE, exit 1 | **CAUGHT** |
| MC: M2 — `mod` in doc + swapped-args arm | lint silent (by design) | silent | EXPECTED MISS |
| MD: arm via `(nth pred-json 0)` + missing doc | lint should DOC_GAP | **silent** | **EVASION** |
| ME: wrong expected ex-type in F4 probe | probe should fail loudly | match=false in JSON, **lein exit 0** | **WEAKENS** |

## Claim-by-claim attack

### Claim 1: F1 lint correctly catches M1 (DOCSTRING_LIE) and DOC_GAP both directions
**Verdict: HONEST AND VERIFIED, with one regex-coupling gap.**

Mutations MA and MB both fire the lint cleanly with the documented
exit code. The error messages are explicit: "DOCSTRING_LIE: predicate
'mod' is listed in translate-predicate's 'Supported translations:'
block but has no matching cond arm in the function body." / "DOC_GAP:
predicate 'lt' has a cond arm in translate-predicate but is not
listed in the 'Supported translations:' docstring block."

The lint's M2 scope-limit is honestly named in its module docstring
(lines 35-37: "A `mod` arm with swapped/wrong semantics that *is*
mentioned in the docstring. Use a translation-result probe for that
class.") This is properly disclosed.

**One real evasion path (mutation MD):** the `_cond_arm_predicate_names`
regex (`r'\(=\s+\(first\s+pred-json\)\s+"([^"]+)"'`, line 114) only
matches arms that dispatch through `(first pred-json)`. An arm written
as `(= (nth pred-json 0) "name")` — semantically equivalent — escapes
detection entirely. I verified this: adding such an arm with no
matching docstring entry left the lint reporting "OK". This is a
modest gap; an honest extension would broaden the regex to `((first|nth)
pred-json(\s+0)?)\s+"NAME"` or use a Clojure parse rather than regex.

### Claim 2: F1 lint's M2 scope-limit is honestly named
**Verdict: HONEST.** Lines 35-37 of `lint_translate_predicate.py`
explicitly call out the M2 case. Mutation MC empirically confirms the
limit holds. The R3 commit message also names this limit
("Demonstrated: re-adding `['mod', m, t] -> [:mod m t]` to the
docstring without an arm fires the lint" — implies coverage of M1
class only). No overclaim.

### Claim 3: F3 validation correctly fires on missing keys
**Verdict: MOSTLY HONEST, with one corner case worth surfacing.**

The 6/6 regression probe in
`test_predicate_reads_validation.py` exhaustively covers the
validate=True + present, validate=True + missing, validate=True +
explicit-empty, validate=False + missing, validate=False + present,
and multi-missing-error-message cases.

Edge cases I additionally verified:
- aborted-tx + missing pr entry: **raises** (validation does not
  consult `obs.aborted`). This is consistent with the docstring's
  strict promise but means a tx that aborts before reaching its
  pr op (a pattern that the existing PostgreSQL driver in
  `harness.py:259, 426` produces — pr op skipped on `obs.aborted.get(tid)`)
  will now raise `PredicateReadShapeError` from the production
  `classify_batch` path. The R2 silent default would have classified
  with `[]`; R3 default refuses. **Behavior change for production
  callers** with no callsite using opt-out (verified: 0 callers in
  `scripts/e13_*.py` or `run_bridge.py` pass
  `validate_predicate_reads=False`).
- wrong key type (string `"0/0"`): **raises** (looks up tuple
  `(0, 0)`, miss).
- wrong-arity tuple `(0, 0, 0)`: **raises** (lookup miss).
- spurious extra entry like `(5, 99)`: **silently dropped** (validation
  is one-directional). A typo that *adds* a wrong-tid key alongside
  the right one would be undetected. This is a minor masking case; the
  caller may believe their typo'd entry was used but actually the
  silent default applied.

### Claim 4: F3 opt-out preserves silent default and isn't accidentally invoked
**Verdict: HONEST.** Default is `True` everywhere
(`elle_bridge.py:61, 214, 232`). All production callers
(`scripts/e13_corpus.py`, `e13_diverse_corpus.py`,
`e13_perf_scaling.py`, `e13_phantom_corpus.py`, `e13_probe.py`,
`e13_ground_truth.py`, `e13_boundary_map.py`, `run_bridge.py`) call
`classify_batch(...)` without the keyword, so default fires. The opt-out
is currently used by zero callers. The probe-side validation locks
both paths.

**One asymmetry**: the production callers do not have an opt-out
override available (they pass observations to `classify_batch` directly
with no kwarg). If aborted-before-pr scenarios start showing up in
real workloads, those callsites will need to either (a) pass
`validate_predicate_reads=False`, (b) populate
`obs.predicate_reads[(tid, j)] = []` for skipped pr ops in the
harness, or (c) handle `PredicateReadShapeError` from
`classify_batch`. None of these is currently in place. R3 has
introduced a latent failure path that's silent today only because
the e13 corpora don't currently emit aborted-before-pr scenarios
through Postgres. The corpora **could**: e.g.
`e13_diverse_corpus.py:152` (S6 aborted_writer with two pr ops in T0)
in principle could hit it if the SUT aborts T0 mid-execution.

### Claim 5: F4 N=2 trigger probe pins cp's exception class so a future cp upgrade fails loudly
**Verdict: WEAKENS_CLAIM. The probe records the mismatch but the
probe runner does not exit non-zero.**

Mutation ME confirms this: I changed the probe's expected ex-type to
`":elle.closed-predicate/some-other-anomaly-type"`. The probe ran,
recorded `:match? false` in `probes4_results.json`, printed
`f4-short-same-kv-collision: match=false  bridge=n/a  hand=n/a` to
stdout, and `lein run -m probe4` still exited 0. There is no
assertion or exit-code propagation in `probe4.clj`'s `-main`
(lines 257-279); it just spits JSON and prints a one-line summary
per probe.

This means: a future cp upgrade that silently changes the ex-type
will produce a probe output of `match=false` — but unless someone
manually inspects the JSON or grep `match=false`, the regression
will not block CI/manual gating. The R3 framing's "if a future cp
upgrade silently changes the throw class, this probe flags the drift"
is HALF true: the probe **records** the drift, but does not **fail**
on it.

A modest fix: add `(when (some #(false? (:match? %)) results)
(System/exit 1))` at the end of `-main`. Without it, the probe is
documentation, not an automated gate.

### Claim 6: F5b corrected docstring matches what cp actually does (cross-tx double-INSERT same key)
**Verdict: HONEST. cp accepts cross-tx and same-tx double-INSERT (and
even same-tx double-INSERT same-VALUE) without anomaly.**

Independent verification (hand-coded probe outside probe4.clj):
- Cross-tx `[:insert :k0 1]; [:insert :k0 2]` →
  `{:strongest :strict-serializable :anomalies []}`. Matches f5b probe.
- Same-tx `[:insert :k0 1] [:insert :k0 2]` →
  `{:strongest :strict-serializable :anomalies []}`. Matches f5a probe.
- Same-tx `[:insert :k0 1] [:insert :k0 1]` (same value) →
  `{:strongest :strict-serializable :anomalies []}`. **Does NOT fire
  the multi-writes-of-same-value exception.** This is an interesting
  asymmetry not noted in the docstring.
- Cross-tx with one fail/rollback writing same value as committed tx →
  `{:valid? true}`. **Does NOT fire** the exception.
- Cross-tx insert→delete→insert reusing value 1 → throws.

The corrected probe4.clj:165-179 docstring ("cp does NOT flag this
as an anomaly… an earlier draft claimed this 'should' be a constraint
violation; that was hypothesized cp behavior, not actual.") is
factually consistent with what I observed.

**However, the broader F4 narrative in `classify.clj:18-22` is still
slightly imprecise**: "cp throws ... whenever a given (key, value)
pair is committed by two writes/inserts in the history. The trigger
is the same-(k, v) collision in cp's processing, NOT history length.
N=2 with `T0:[:w :k0 1]; T1:[:w :k0 1]` is sufficient." The N=2
example is correct, but the general statement is too broad: I
empirically confirmed that **same-tx** writes/inserts of the same
(k, v) do NOT trigger the exception, and writes by **failed** txs
do NOT count. The honest constraint is "two **committed** writes/
inserts of the same (k, v) **in distinct transactions**." The probe
itself uses cross-tx (`:process 0` and `:process 1`), so the probe's
empirical demonstration is correct, but the prose around it is
slightly broader than what cp actually does.

### Claim 7: F1 + F3 interaction (opt-out cleanly testable)
**Verdict: HONEST in test code; UNTESTED in production code.**

`test_predicate_reads_validation.py` cases 4 and 5 lock down both
opt-out paths cleanly. There is no ambiguity at the test layer.

In production, no caller currently passes `validate_predicate_reads=False`,
so the test doesn't constrain anything live. If a future caller needs
the silent-default path (e.g. a corpus that legitimately produces
aborted-before-pr observations), they would have to remember to
thread the kwarg through both `classify` and `classify_batch`. The
docstring at `elle_bridge.py:79-83` correctly documents this, but
there's no compile-time check that a caller can't accidentally drop
the kwarg.

### Claim 8: 12/12 audit + 5/5 probes + F1 lint clean (reproduces)
**Verdict: HONEST.** Reproduced byte-identical:
- `bridge_verdicts.json`, `handcrafted_verdicts.json`,
  `probes4_results.json` all match committed (`git diff` clean).
- 12/12 audit: 0 divergences.
- 5/5 probes: all `match=true`.
- 6/6 F3 validation regression: all PASS.
- F1 lint: exit 0 with `OK: ... ['all', 'eq', 'in_set', 'range']`.
- JAR rebuilt clean from un-mutated source after each mutation;
  source md5s confirmed pre/post.

## Bottom line

The R3 cleanup substantively addresses all four R2 findings:
- **F1 regression guard exists and works** for the M1 / DOC_GAP class
  (mutations MA and MB confirmed).
- **F3 harness validation is real and tested**, with appropriate
  opt-out and a 6-probe regression file.
- **F4 framing is now factually accurate** for the cases the probe
  exercises (N=2 cross-tx same-(k, v) trigger).
- **F5b stale comment is corrected** and matches independently-verified
  cp behavior.

But three R3 claims still don't fully survive scrutiny:

1. **F1 lint has a regex-coupling evasion path.** A `cond` arm using
   `(nth pred-json 0)` instead of `(first pred-json)` (mutation MD)
   bypasses the lint entirely. The lint's design assumes only one
   dispatch idiom; switching idioms while adding an unwitting arm
   silently passes. This is a small, fixable gap; the experimenter
   may want to broaden the regex or add a comment locking the idiom.

2. **F4 probe records but does not enforce the cp exception class.**
   `lein run -m probe4` exits 0 even when one of its probes returns
   `match=false`. A future cp upgrade silently changing the throw
   class would land in JSON only, never blocking a manual gate. The
   R3 commit's framing "this probe flags the drift" is half true
   (records, doesn't fail). One-line fix: add `(System/exit 1)` if any
   `:match?` is false in `-main`.

3. **F3 default-True validation introduces a latent regression risk
   for aborted-tx+pr-op observations.** The PostgreSQL driver's
   abort-skip path produces observations where a pr op never runs
   and `predicate_reads[(tid, op_idx)]` is unset. Default
   `validate=True` will now raise `PredicateReadShapeError` from
   the production `classify_batch`, where pre-R3 it would have
   classified with the silent `[]` default. No production caller
   passes `validate_predicate_reads=False`. This isn't fired by the
   current corpora (verified by examining the e13 scripts), but the
   shape is one S6-style aborted-writer-with-pr-reader DB-induced
   abort away from breaking. The R3 commit doesn't acknowledge this
   API contract change.

Plus one factual-precision issue:

4. **F4 docstring narrative in `classify.clj:18-22` is too broad.**
   It implies "any two writes/inserts of same (k,v)" trigger the
   exception, but empirically: (a) same-tx same-(k,v) does NOT
   trigger; (b) failed-tx writes do NOT count. The correct
   characterization is "two committed writes/inserts of same (k,v)
   in distinct transactions." The probe itself uses the correct
   cross-tx setup; the prose around it is the imprecise part.

## Recommended honest restatement

> H10 R3 cleanup: SUPPORTED with caveats.
> - F1 lint catches DOCSTRING_LIE and DOC_GAP for arms dispatched
>   via `(first pred-json)`. Lint regex couples to that exact idiom;
>   an arm using `(nth pred-json 0)` would evade detection.
> - F3 harness validation raises `PredicateReadShapeError` on missing
>   `(tid, op_idx)` keys with default `validate_predicate_reads=True`
>   and a documented opt-out. The validation does not exempt aborted
>   txs, which is a behavior change vs pre-R3: production callers in
>   `scripts/e13_*.py` will now raise on aborted-before-pr observations
>   instead of silently classifying them. None of the current corpora
>   trigger this, but the shape is reachable from the existing
>   PostgreSQL driver's abort-skip path.
> - F4 probe demonstrates the N=2 cross-tx same-(k, v) trigger and
>   records the cp exception class in JSON. The probe runner does
>   NOT exit non-zero on `match=false`, so a future cp upgrade
>   changing the throw class will not block CI; it will only show
>   up in a JSON output line.
> - F5b cosmetic comment is corrected; cp's actual behavior on cross-tx
>   double-INSERT (no anomaly) is accurately described.
> - F4 narrative in classify.clj's namespace docstring is slightly
>   broader than what cp does — same-tx same-(k, v) does NOT trigger,
>   failed-tx writes do NOT count. The probe correctly uses cross-tx;
>   only the prose is imprecise.

## Specific code changes that would address remaining findings

1. **F1 lint regex-coupling fix.** Either:
   - Broaden `_cond_arm_predicate_names` regex to also match
     `(nth pred-json 0)` and `(get pred-json 0)`:
     ```python
     re.finditer(
         r'\(=\s+\((?:first|(?:nth|get)\s+pred-json\s+0)\s*pred-json?\)?\s*"([^"]+)"',
         block)
     ```
     (or simpler: split into two regexes).
   - OR: lint the docstring against the cond's outermost form using a
     real Clojure parser (`edamame` or similar) rather than regex.
   - OR: add a comment to the lint declaring the dispatch-idiom
     assumption explicitly so a future maintainer knows.

2. **F4 probe enforcement.** Add at the end of `probe4.clj::-main`:
   ```clojure
   (when (some #(false? (:match? %)) results)
     (println "FAIL: at least one probe match=false")
     (System/exit 1))
   ```
   This converts the probe from documentation to a CI-blocking gate.

3. **F3 production-caller awareness.** Either:
   - Document the aborted-tx-pr-op caveat in `elle_bridge.py`'s
     `observation_to_history_json` docstring so callers know to
     populate `obs.predicate_reads[(tid, j)] = []` for skipped pr
     ops, OR
   - Have the validation exempt ops in aborted txs (`if not
     obs.aborted.get(tid)` guard around the pr-check loop), OR
   - Have the harness drivers populate `[]` for any pr op in an
     aborted tx as part of the abort handler (so the contract holds
     by construction).
   The current state silently introduces a latent crash path that
   neither caller-side nor harness-side code is aware of.

4. **F4 docstring precision.** Update `classify.clj` lines 18-22 to
   say "two committed writes/inserts of the same (key, value) pair
   in distinct transactions" — the same-tx case empirically does
   NOT trigger.

---

**State at end of review:**
- `git status` clean.
- `classify.clj` md5: `f2ca00ec8c941967eebaf7cd0dd6fcd5` (matches HEAD).
- `probe4.clj` md5: `70aaa3a92bd1e0aa004670d4c2bcf3b6` (matches HEAD).
- JAR rebuilt clean from un-mutated source.
- Final 12/12 audit + 5/5 probes + 6/6 F3 validation + F1 lint clean
  reproduce byte-identical to committed outputs.
- `git diff` clean for everything except this red-team report.
- All temporary `red_team_*.clj` files in
  `scripts/h10_bridge_audit/` removed; all temporary `/tmp/*.py`
  scratch files retained in `/tmp` (not committed).
