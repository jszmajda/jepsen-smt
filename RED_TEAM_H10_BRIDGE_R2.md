# Red-team review of H10 bridge faithfulness — Round 2 cleanup

**Reviewing commit:** 4ddc6d3 (worktree `agent-aee17172c60fd1708`),
diffed against R1 baseline `b53a11e`.
**Claim under review:** the R1 caveats (F1, F3, F5) are now resolved or
honestly downgraded; F4 punt is honest; original 12/12 audit + new 4/4
R2 probes still hold; bridge faithfulness story survives.

## Methodology

1. Verified `git status` clean at 4ddc6d3 and re-ran the bridge audit
   end-to-end:
   - `python3 run_bridge.py` → `bridge_verdicts.json`
   - `lein run` (handcrafted.clj) → `handcrafted_verdicts.json`
   - `python3 compare.py` → 0 / 12 divergences (matches claim).
   - `lein run -m probe4` → 4/4 R2 probes match (matches claim).
   - All produced files **byte-identical** to the committed
     `handcrafted_verdicts.json` and `probes4_results.json`.
2. Read the F1 docstring change in classify.clj. Tested whether the
   docstring's claim about cp's native acceptance of `[:mod m t]` is
   factually correct by feeding cp a hand-coded `:rp [:mod 2 0]` history.
3. Hand-coded probes (`red_team_probe.clj`, in `/tmp` only — file was
   removed before exit) covering:
   - cp's actual acceptance of `[:mod m t]` (probe A).
   - bridge's routing of `["mod", 2, 0]` through `translate-predicate`
     (probe C).
   - cp's behavior on double-INSERT same key, intra-tx (probe D).
   - cp's behavior on double-INSERT same key, cross-tx (probe E).
   - F4 trigger conditions on **short** histories (probes F, G, H, J).
   - F3 silent default vs typo'd key in a scenario where the correct
     value is *non-empty* (probe I).
4. Ran two mutation tests:
   - **M1**: re-introduce `[:mod m t]` to the supported-language line in
     classify.clj's namespace docstring (regress F1's fix). Rebuild JAR
     (`lein uberjar`), re-run audit + R2 probes.
   - **M2**: introduce a `mod` arm in `translate-predicate` that swaps
     `m` and `t` (silent mistranslation). Rebuild JAR, re-run audit + R2
     probes.
5. Restored `classify.clj` to 4ddc6d3 bytewise (md5
   `5ab4565b9f2f273349931d4b4965860e` verified pre/post),
   rebuilt clean JAR, and re-confirmed 12/12 + 4/4 byte-identical with
   committed outputs.

## Mutation results

### M1 — regress F1: re-add `[:mod m t]` to the docstring's "supported language" line
- Predicted catch path: any docstring lint, audit comparing docs to
  code behavior, or probe routing `["mod", ...]` and asserting that the
  bridge correctly returns "untranslatable."
- Actual outcome: **0 / 12 audit divergences. 4 / 4 R2 probes still
  match.** No tooling caught the doc/code mismatch's reintroduction.
- **Verdict:** WEAKENS_CLAIM. The F1 fix is doc-only with no automated
  guard; the experimenter's R2 disposition relies on a human eye to
  notice the docstring drift in future code review.

### M2 — silently mistranslate `["mod", m, t]` → `[:mod t m]` (args swapped)
- Predicted catch path: any probe with a `mod` predicate plus a
  pred-result-set that distinguishes the correct vs swapped semantics.
- Actual outcome: **0 / 12 audit divergences. 4 / 4 R2 probes still
  match.** Neither the audit nor the R2 probes contain a `mod`-using
  case, so the mistranslation is silently accepted.
- **Verdict:** WEAKENS_CLAIM. Adding a malicious `mod` arm to the
  bridge has zero observable consequences in current tests. The
  experimenter explicitly took the position that `mod` is out of scope
  for the bridge — but the documented escape hatch ("add the
  corresponding arm... if a future workload needs `mod` support") is
  not protected by any test. Adding `mod` later carries a silent-bug
  risk the audit will not detect.

## Claim-by-claim attack

### Claim 1: "F1 is fully resolved"
**Verdict: PARTIALLY HONEST, but weaker than the R2 commit message
suggests.**

The new docstring (lines 9–13 of classify.clj) is factually correct on
the technical question:
- Probe A confirmed cp **does** natively accept `[:mod 2 0]` —
  classified `:strict-serializable` with no anomalies, no exception.
- Probe C confirmed the bridge **does not** translate `["mod", 2, 0]`;
  it returns `{:supported false, :reason "history contains a predicate
  not in closed-predicate's language"}`. So the docstring's two
  factual claims hold.

But two issues:
1. The fix is doc-only. Mutation M1 shows the docstring can drift back
   to lying about cp's supported subset and nothing flags it. The R2
   commit's framing ("F1 (doc/code drift): removed from translate-
   predicate's supported-predicates docstring") implies a regression
   guard, but there isn't one.
2. The R2 commit message and the docstring both invite a future
   maintainer to "add the corresponding arm to translate-predicate
   below" — but mutation M2 demonstrates that a silently-broken arm
   added in good faith would not be caught by either the audit or
   probe4.clj. The escape hatch is unguarded.

The R2 commit message's verb "fixed" should arguably be "documented."
The drift is gone *today*, in this commit's snapshot. There is no
new test, lint, or assertion that prevents reintroduction.

### Claim 2: "F3's 'harness layer's job' framing is correct"
**Verdict: FRAMING IS HONEST, BUT VACUOUSLY SO. The harness has no
validation, so the failure mode the framing punts to other layers
isn't actually caught anywhere.**

The R2 cp-mops-for-tx docstring (lines 182–192) reads:
> F3: if a `pr` op's `tid/op_idx` key is missing from `predicate-reads`,
> the result-set defaults to `[]` (empty match). This is intentional but
> masks Python-side typos in the harness. The bridge is the wrong place
> to reject — `[]` is a legitimate observation. Probe `f3-missing-pr-
> entry` exercises this.

Probes f3a and f3b confirm that the silent default and explicit `[]`
produce the same verdict in scenarios **where the correct result is
already empty.** Probe f3a's setup (T0 writes k0=100; T1 pred-reads
eq,v,100) is one such scenario: the hand-coded baseline supplies `{}`
(empty match), and the bridge's silent default of `[]` matches it. So
the probes are technically correct *for the cases they construct.*

But the broader F3 risk — that a harness-side typo silently degrades a
real anomaly into a non-detection — is **not eliminated.** I constructed
a different scenario (probe I in red_team_probe.clj):

```
T0 [time 0..1]  insert k0=42
T1 [time 2..3]  pred-read eq,v,42
```

| `predicate_reads` value      | bridge's strongest cp verdict | bridge anomalies        |
|------------------------------|-------------------------------|-------------------------|
| `{"1/0": [[0, 42]]}` (correct) | `:strict-serializable`       | `[]`                    |
| `{"1_0": [[0, 42]]}` (typo)   | `:serializable`              | `[":G-single-realtime"]` |
| `{}` (empty)                  | `:serializable`              | `[":G-single-realtime"]` |

The verdicts genuinely differ. So a single-character typo in the
harness's `f"{tid}/{j}"` key format would silently flip the bridge's
verdict from strict-ser to serializable on a real-time insert→pred-read
chain. The R2 commit's claim that the silent default is
"indistinguishable from explicit []" is **only true in the f3a/f3b
scenarios where the explicit [] is correct.** When the correct answer
is non-empty, the silent default is materially wrong.

I checked `src/jepsen_smt/elle_bridge.py` for harness-side validation
and there isn't any — line 67 just has `if (tid, j) in obs.predicate_reads:`
with no else-branch and no consistency check that every `pr` op has a
matching entry. The "harness layer's job" punt is correct in principle
and **vacuous in practice**: nothing on either side validates this.

The R2 disposition is more honestly described as: "F3 acknowledged but
not mitigated; the bridge documents the gap and adds two probes that
exercise the consistent-with-empty subset."

### Claim 3: "F5's 'bridge stays faithful' framing is correct"
**Verdict: HONEST. cp does silently accept double-INSERT same key
(both intra-tx and cross-tx); the bridge mirrors cp.**

Probe D (intra-tx) and probe E (cross-tx) confirmed by hand:
- Same-tx `[:insert :k0 1] [:insert :k0 2]`: cp returns
  `:strict-serializable`, no anomalies.
- Cross-tx `T0:[:insert :k0 1]; T1:[:insert :k0 2]`: cp returns
  `:strict-serializable`, no anomalies.

The bridge's silent passthrough therefore is faithful. f5a and f5b
match cp directly.

**One minor cosmetic issue with the f5b probe:** its docstring on lines
156–160 of probe4.clj says *"This case **should** surface as an anomaly
via cp's WW-conflict detection (two inserters of the same key with no
DELETE between them)."* The probe's actual `:match?` is true and both
sides report `:strict-serializable` with empty anomaly sets — i.e. cp
**doesn't** flag the cross-tx double-INSERT, contrary to the probe's
own description. Either the description is editorial leftover from a
hypothesized cp behavior that was wrong, or it's stale text. In either
case it's not a faithfulness bug; it's a stale comment.

### Claim 4: "The 4 R2 probes test what they claim"
**Verdict: PARTIALLY. f3a, f3b, f5a all do; f5b's docstring asserts
behavior it doesn't actually verify.**

- f3a: tests "missing pr entry → silent default [] matches explicit
  [] when the correct value is also empty." ✓ (does what it says)
- f3b: same for multiple missing entries. ✓
- f5a: tests bridge passthrough on intra-tx double-INSERT matches
  hand-coded. ✓
- f5b: claims to verify cp's WW-conflict detection on cross-tx
  double-INSERT, but cp doesn't actually flag it; the probe just
  shows bridge-and-hand both return strict-ser. The probe's claim
  is mismatched with its assertion.

**Catches a regression?**
- M1 (docstring lie): NO — probes don't touch docstring content.
- M2 (silently broken `mod` arm): NO — no probe uses `mod`.
- A hypothetical regression where the bridge silently dropped one of
  two same-tx inserts: f5a *would* catch this only because the
  hand-coded baseline retains both. Tested mentally, not actually
  mutated.
- A regression where the silent-default-to-`[]` was changed to
  silent-default-to-`[[0, 0]]` (some bogus value): f3a's hand-coded
  baseline supplies `{}` so this *would* diverge from the bridge's
  output. f3a does protect this single regression class.

So the R2 probes add real coverage for two specific failure modes
(silently-truncated input, silently-altered default), but do not
expand mutation-detection beyond the f3a/f3b scenarios.

### Claim 5: "The original 12/12 actually still holds"
**Verdict: HONEST. Reproduced byte-identical.**

- `bridge_verdicts.json` from `python3 run_bridge.py` matches committed.
- `handcrafted_verdicts.json` from `lein run` matches committed
  byte-identical (`diff` clean).
- `probes4_results.json` from `lein run -m probe4` matches committed
  byte-identical.
- JAR mtime > source mtime: `elle-bridge.jar` `1777733117` >
  `classify.clj` `1777733027`. Build is fresh.
- Mutation revert path verified: classify.clj md5 matches
  pre-mutation snapshot before and after each rebuild;
  `git status` clean at end.

### Claim 6: "F4 punt is honest"
**Verdict: WEAKENS_CLAIM. The "long degenerate histories" framing is
factually inaccurate. F4 fires on N=2.**

The R2 commit message and HYPOTHESES.md both characterize F4 as firing
"only on long degenerate histories the project doesn't currently
emit." I tested with three short histories:

| Probe | History | Outcome |
|-------|---------|---------|
| F (`rt-F-short-multi-write-2tx`) | N=2: `T0:[:w :k0 1]; T1:[:w :k0 1]` | cp throws `:multiple-writes-of-same-value` |
| G (`rt-G-short-multi-write-3tx`) | N=3: same write thrice | cp throws |
| H (`rt-H-short-multi-insert-2tx`) | N=2: `T0:[:insert :k0 1]; T1:[:insert :k0 1]` | cp throws |
| J (`rt-J-insert-delete-insert-samevalue`) | N=3: insert/delete/insert with same reused value | cp throws |

Going through the Python wrapper (`_run_bridge`) on probe F:
```
RuntimeError: Elle bridge failed (rc=1):
stderr: Exception in thread "main" clojure.lang.ExceptionInfo: throw+: {:type :elle.closed-predicate/multiple-writes-of-same-value, :key :k0, :value 1, ...}
```

So the failure mode is:
- Trigger: any `(key, value)` pair appearing in two committed write or
  insert ops, regardless of N or whether there's a DELETE between them
  (probe J shows even an insert→delete→insert lifecycle re-using value
  1 fires the exception).
- N=2 is sufficient (smallest possible).
- Python harness sees this as `RuntimeError` (or a TIMEOUT if its
  60s default `timeout_s` fires before the JVM finishes).

The "long degenerate" framing is dual-wrong:
1. **Length is not the trigger.** Same-value collision is.
2. **The project does emit this shape** under at least one realistic
   workload. Looking at `src/jepsen_smt/campaign.py`, write values are
   `100 + tid * 100` or `100 + i * 100` — usually distinct, so most
   histories avoid the trigger. But e13's `INSERT-DELETE-INSERT-NULL`
   case in `e13_boundary_map.py` **only** avoids it because it picks
   value `1` then value `5`. Pick the same value twice (e.g. an
   inferred-from-DB value that happens to match) and the bridge
   crashes. This is exactly the silent-degradation-mode failure the
   audit is designed to catch.

The honest punt would be: "F4 is reachable on N=2 same-(k,v)
histories. The current generators avoid this by encoding (key, value)
distinctness. F4 will surface as a `RuntimeError` from `_run_bridge`
the first time a workload generator (or a Postgres SUT returning a
recycled value) violates the implicit `(key, value)` distinctness
constraint."

### Claim 7 (implicit): "12-case audit is sensitive enough to detect bridge regressions"

**Verdict: STILL WEAK on `mod`-class regressions, plus the R1-noted
`:time` blind spot.**

Combining R1's mutation 2 (drop `:time`) with my M1 (docstring lie)
and M2 (silent mod mistranslation):
- Drop `:time`: caught only by probe 11 (reverse-time, not in main
  audit). [R1 finding, still applies.]
- Doc/code drift on `mod`: caught by nothing.
- Silent mistranslation on `mod`: caught by nothing.

The 12-case audit covers `:true`, `[:= N]` (via 3 distinct routings),
and `:elle-bridge/untranslatable`. It does **not** cover the
`[:mod m t]` arm of cp's predicate language. Since the experimenter's
docstring explicitly invites adding such an arm in the future, the
audit's coverage gap is doc-acknowledged but unprotected.

## Bottom line

The Round 2 cleanup makes the code honest about three of four R1
findings (F1, F3, F5) in the sense that the docstrings now match the
implementation as it stands at 4ddc6d3. The 4 R2 probes correctly
exercise the silent-default and same-tx-double-INSERT paths, and the
12-case audit reproduces byte-identical.

But three claims do not survive scrutiny:
1. **F1 is "fully resolved" only as a snapshot, not as a regression
   guard.** Mutations M1 (lie about `mod` in docstring) and M2 (silently
   broken `mod` translation arm) both pass all tests.
2. **F3's "harness layer's job" framing is vacuous.** The harness has
   no validation. A typo in the Python `f"{tid}/{j}"` key shape
   silently flips bridge verdicts (probe I: strict-ser ↔ ser).
3. **F4's "long degenerate" framing is factually wrong.** N=2 with
   same `(k, v)` is enough. The project's avoidance of this shape is
   incidental to the value-generation conventions in
   `campaign.py`/`e13_boundary_map.py`, not a structural property of
   what the project emits.

The bridge translation itself remains faithful on the cases the audit
covers, and 12/12 + 4/4 reproduces. So the high-level H10 SUPPORTED
verdict still holds for the audit's case set. The R2 cleanup did not
introduce new bugs; it modestly strengthened test coverage on F3 and
F5 in their easy direction; and it left F4 mischaracterized.

## Recommended honest restatement

> H10 (closed-predicate bridge faithfulness on the audit's case set):
> SUPPORTED with caveats. On 12 hand-curated boundary cases plus 4 R2
> robustness probes, the bridge's verdicts and anomaly sets match a
> hand-coded Elle baseline written from cp's docstring. Round-2
> cleanup made the namespace docstring factually accurate as of
> 4ddc6d3 (no longer claims `[:mod m t]` is supported; explicitly
> notes cp's native acceptance plus the bridge's translate gap). New
> probes f3a/f3b/f5a/f5b match. **Caveats not eliminated by R2:**
> - **F1 has no regression guard.** A future docstring edit
>   reasserting `[:mod m t]` support, or a future translate-predicate
>   `mod` arm with swapped/wrong semantics, would pass all 16
>   audit+probe checks. Tracking only by code review.
> - **F3 silent default is only safe when correct value is empty.**
>   If a `pr` op has a non-empty correct result-set and the
>   harness-side `tid/op_idx` key is mistyped, the bridge silently
>   substitutes `[]` and produces a verdict that differs from the
>   correct one by at least one consistency rung (demonstrated:
>   `:strict-serializable` → `:serializable`; `[]` → `[G-single-realtime]`).
>   The harness has no shape-validation layer, so the R2 disposition's
>   "harness's job" framing is vacuous in current code.
> - **F4 fires on N=2 same-(key, value) histories**, not "long
>   degenerate" ones. The project's current generators avoid the
>   trigger by encoding distinct values, but this is a convention,
>   not a constraint. Any workload (or DB return) that recycles a
>   value will crash the bridge with a Python `RuntimeError`.
> - The realtime sub-claim still depends on probe 11 (reverse-time,
>   in `probe3.clj`) — the 12 boundary cases alone are not sensitive
>   to a missing `:time` in the cp builder. [R1 finding, unchanged.]

## Specific code changes that would address remaining findings

1. **F1 regression guard:** add a probe to `probe4.clj` or a new
   `probe5.clj` that:
   - feeds the bridge `["mod", 2, 0]` and asserts the result is
     `{:supported false}` (catches doc/code drift in the
     supported-language enumeration).
   - hand-codes a cp history with `[:rp [:mod 2 0] {:k0 0, :k2 2}]`
     and asserts the verdict (catches a future correctly-implemented
     `mod` arm regressing).
   - adds a third probe with `["mod", 2, 1]` and asserts the result
     uses `[:mod 2 1]` semantics (catches argument-swap bugs of the
     M2 class). This requires actually adding the `mod` arm; a
     placeholder version that just asserts current behavior is
     `:elle-bridge/untranslatable` would at least lock down the
     observable behavior.

2. **F3 mitigation:** add to `observation_to_history_json` in
   `src/jepsen_smt/elle_bridge.py` a validation pass:
   ```python
   for tid, txn in enumerate(sk.transactions):
       for j, op in enumerate(txn.ops):
           if op.kind == OpKind.PR and (tid, j) not in obs.predicate_reads:
               raise ValueError(f"missing predicate_reads entry for ({tid}, {j})")
   ```
   This puts the validation at the layer the R2 docstring says it
   belongs, not at the bridge. Currently nothing performs this check.

3. **F4 mitigation:** wrap the cp `check` call in
   `(try+ ... (catch [:type :elle.closed-predicate/multiple-writes-of-same-value]
   ex# {:supported false :reason "history violates cp's unique-(key,value) constraint"}))`.
   This is the same recommendation as R1, still unaddressed.

4. **F4 framing fix:** update HYPOTHESES.md and the R2 commit's
   description to say "fires on any history with two committed writes
   of the same (key, value), regardless of length" rather than "long
   degenerate." The current framing understates the failure surface.

5. **F5 stale comment:** update probe4.clj line 158 to remove "should
   also be a constraint violation" since the probe shows it isn't.

---

**State at end of review:**
- `git status` clean.
- `classify.clj` md5: `5ab4565b9f2f273349931d4b4965860e`,
  matching the committed file at 4ddc6d3.
- JAR rebuilt clean from un-mutated source after each mutation.
- Final 12/12 audit + 4/4 R2 probe outputs byte-identical to committed
  `handcrafted_verdicts.json` and `probes4_results.json`.
