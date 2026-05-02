# Red-team review of H10 bridge faithfulness audit

**Reviewing commit:** b53a11e (worktree `agent-a3daa502032cc2f2e`).
**Claim under review:** the closed-predicate bridge translation is
faithful — 12/12 boundary cases + 12/12 adversarial probes match
hand-coded Elle baselines.

## Methodology

1. Reproduced the audit cleanly (`run_bridge.py` + `lein run` over
   `handcrafted` + `compare.py`): **0 divergences / 12 cases**, exactly
   matching the experimenter's claim. Probe-3 outputs also reproduce.
2. Walked every branch of `translate-predicate` and every kind in
   `cp-mops-for-tx` / `build-cp-history`; tabulated which audit case (if
   any) exercises each branch.
3. Wrote 16 additional adversarial probes targeting paths the
   experimenter skipped (predicate-on-key, open-range, empty/multi
   `in_set`, `mod`, nil predicate, non-int eq, tid-as-string, multi
   distinct preds, double-INSERT, intra-tx INSERT/DELETE, orphan-INSERT,
   negative key, long history, pr-key collision, `cond`-walk-coverage).
4. Ran 5 mutation tests: introduced a known bug into the bridge,
   rebuilt the JAR (`lein uberjar`), re-ran the 12-case audit, and
   recorded whether `compare.py` flagged divergences.
5. Restored `classify.clj` to b53a11e bytewise (md5 verified) and
   re-ran the audit to confirm clean state.

## Mutations attempted

### Mutation 1: off-by-one in `[:= N]` translation
- **What I changed:** in `translate-predicate`, swap
  `[:= (nth pred-json 2)]` → `[:= (inc (nth pred-json 2))]`.
- **Hypothesis if claim is real:** every `eq,v,N` case should diverge;
  audit detects.
- **Hypothesis if artifactual:** audit's 12 cases don't touch the eq
  arm in a way that distinguishes `N` from `N+1`.
- **What actually happened:** **3/12 cases diverged** —
  `membership-phantom (eq)` (cp:s-ser vs rc), `insert-phantom`
  (cp:ser vs rc), `pred-read missing-row` (cp:s-ser vs ser).
- **Verdict:** SUPPORTS_CLAIM. Audit catches off-by-one in eq.
- **Note:** value-phantom and others use `[:all]` so are insensitive
  to this mutation; that's expected.

### Mutation 2: drop `:time` from cp build-cp-history
- **What I changed:** in `build-cp-history`, remove the
  `cond-> ... (assoc :time ...)` so cp ops have no `:time` field.
- **Hypothesis if claim is real:** real-time-sensitive cases like
  `pred-read missing-row` and `INSERT-DELETE-INSERT-NULL` should
  diverge; audit detects.
- **Hypothesis if artifactual:** audit cases use anomaly types that
  don't depend on realtime ordering; mutation slips through.
- **What actually happened:** **0/12 main-audit cases diverged.**
  Probe 11 (reverse-time, in `probe3.clj`) DID catch the divergence:
  bridge=`:serializable`, hand=`:strict-serializable`. Probes 10 and
  12 still matched.
- **Verdict:** WEAKENS_CLAIM (for the 12 main cases) /
  SUPPORTS_CLAIM (only because probe 11 exists).
- **Note:** This is the most important finding. If you removed probe
  11, the audit would silently accept a regression that drops the
  2026-04-26 realtime fix. The 12 boundary cases alone do **not**
  detect a missing realtime signal in the cp builder, because their
  realtime-driven verdicts still happen to fall on the same lattice
  rung as the non-realtime verdict (`:serializable`). The
  experimenter's claim that "Probe 11 confirms the realtime fix is
  intact" is correct but load-bearing — probe 11 is doing all the
  work for that sub-claim.

### Mutation 3: drop init-key inference (empty init)
- **What I changed:** in `build-cp-history`, set `init-value {}`
  unconditionally instead of enumerating `(range n-keys)`.
- **Hypothesis if claim is real:** cases relying on a populated
  initial universe (membership-phantom, delete-phantom) should
  diverge; audit detects.
- **What actually happened:** **2/12 diverged** —
  `membership-phantom (eq)` and `delete-phantom`. Both reported
  cp=`:strict-serializable` instead of `:read-committed`, with
  empty anomaly sets vs `[G-single, strong-PL-2-cycle-exists]`.
- **Verdict:** SUPPORTS_CLAIM.

### Mutation 4: collapse `[:= N]` → `:true` (lose selectivity)
- **What I changed:** in `translate-predicate`, replace
  `[:= (nth pred-json 2)]` with `:true`.
- **What actually happened:** **2/12 diverged** —
  `membership-phantom (eq)` (cp:s-i, anom `[predicate-read-miss]`)
  and `pred-read missing-row` (cp:s-i, anom `[predicate-read-miss]`).
- **Verdict:** SUPPORTS_CLAIM.

### Mutation 5: pr-key collision (`(str j)` instead of `(str tid "/" j)`)
- **What I changed:** in `cp-mops-for-tx`, change `pr-key (str tid
  "/" j)` to `pr-key (str j)`. Predicate-result lookups now collide
  across transactions.
- **What actually happened:** **5/12 diverged.**
- **Verdict:** SUPPORTS_CLAIM (audit very sensitive to this class of
  bug).

## Other findings (no mutation, just probing)

### F1: `[:mod m t]` is documented but not actually translated
- The classify.clj namespace docstring at line 5–6 lists `[:mod m t]`
  as a supported cp predicate, and the JSON schema example at line 12
  shows `'mod', M, T` as a valid predicate kind.
- `translate-predicate` has no arm for `mod`; it falls through to the
  `:else` clause and returns `:elle-bridge/untranslatable`.
- Probed via `["mod", 2, 0]` → bridge correctly returns unsupported,
  but the docstring promises support that doesn't exist.
- **Severity:** mild documentation drift. `elle.closed-predicate`
  itself accepts `[:mod m t]`, so a future reader of classify.clj
  who trusts the docstring may add a `mod`-emitting predicate to E13
  and silently see it dropped to `untranslatable`. This is exactly
  the silent-degradation class the audit is trying to rule out.
- **Recommended fix:** either add the translation arm
  `(= (first pred-json) "mod") [:mod (nth pred-json 1) (nth pred-json 2)]`,
  or remove `[:mod m t]` from the docstring.

### F2: cond-branch coverage of translate-predicate is complete in audit + my probes combined
Branch table (✓ = covered before my work, ✓+ = covered by my probes):

| Branch | Audit case | My probe |
|---|---|---|
| nil predicate | — | ✓+ R6 |
| ['all'] → :true | value-phantom, delete-phantom, S2-shape, ... | (already covered) |
| ['eq','v',N] (int) | membership-phantom | ✓+ R7 (non-int rejection) |
| ['eq','k',N] | — | ✓+ R1 |
| ['eq','v',str] | — | ✓+ R7 |
| zero-width range | (probe 1) | ✓+ R-cond range_zw_string_v / range_zw_other_dim |
| open range | — | ✓+ R2 |
| 3-arg range | — | ✓+ R-cond range_3args |
| singleton in_set | (probe 2) | ✓+ R-cond in_set_other_dim, in_set_string |
| empty in_set | — | ✓+ R3 |
| multi-element in_set | — | ✓+ R4 |
| in_set on 'k' | — | ✓+ R-cond in_set_other_dim |
| ['mod',M,T] | — | ✓+ R5 (it's broken — see F1) |
| unknown shape | — | ✓+ R-cond unknown |

The experimenter's audit only directly exercised 4 of ~14 distinct
translate-predicate branches. The remaining 10 untranslatable-side
branches are dead silently if the input doesn't hit them. My probes
verify all such branches return `:elle-bridge/untranslatable` as
intended.

### F3: `predicate_reads` defaults silently to []
Probe 9 (existing) confirms this. But: a typo in the Python harness
that shifts `tid/j` keys (e.g. `0/0` becomes `0_0`) would silently
treat all predicate reads as empty, dropping predicate-read-miss
detection. Bridge has no key-shape validation. Worth a future
defensive check.

### F4: `:multiple-writes-of-same-value` cp constraint not surfaced
My probe R14 (long history with all writes to same key/value) errored:
`elle.closed-predicate/multiple-writes-of-same-value` exception. The
bridge does not catch and convert this to a friendly verdict; it
propagates a Clojure exception. This is a cp semantic constraint
(each (key, value) pair must be a unique write target), not a bridge
bug, but the bridge doesn't degrade gracefully. For the project's
typical small histories this is unlikely to fire; for longer
sweeps it might surface noisily.

### F5: Double-INSERT same key in same tx is silently accepted
Probe R10: a tx with `[:insert :k0 1] [:insert :k0 2]` is passed
through to cp without rejection or warning, which returns
`:strict-serializable` (no anomaly). The bridge has no validation
that the input shape is sensible. Not a bridge translation bug per
se, but an example of "garbage in, garbage out" that the bridge
doesn't guard against.

## Bottom line

The H10 bridge faithfulness audit is **well-targeted on the cases it
selected and the experimenter's claim of 12/12+12/12 reproduces.**
The audit catches realistic introduced bugs in 4 of 5 mutation
classes:
- off-by-one eq translation: caught in 3/12
- collapse `[:=]` → `:true`: caught in 2/12
- drop init-key inference: caught in 2/12
- pr-key collision: caught in 5/12

**One mutation slipped past the 12-case audit and is only caught by an
adversarial probe**: dropping `:time` from cp's `build-cp-history`. The
12 boundary cases are not, individually, sensitive to a missing
realtime signal in the cp path; only probe 11 (reverse-time)
distinguishes "realtime present" from "realtime absent" by flipping
strict-ser ↔ ser. So the audit-as-a-whole catches it, but the 12-case
core does not.

Two true findings independent of mutations:
1. **F1 (mod)**: classify.clj's docstring claims `[:mod m t]` is
   supported, but the bridge translates it to `:elle-bridge/untranslatable`.
   Doc/code drift.
2. **F4 (multi-write)**: long histories with degenerate value
   distributions throw exceptions rather than degrading cleanly. A
   robustness gap, not a translation bug.

These are minor. The core claim — "the bridge translation is faithful
on cases the audit covers and produces verdicts that match a
hand-coded baseline written from the cp docstring" — survives.

## Recommended honest restatement

> H10 (closed-predicate bridge faithfulness on the audit's case set):
> SUPPORTED. On 12 hand-curated boundary cases plus 12 adversarial
> probes, the bridge's verdicts and anomaly sets match an independent
> hand-coded Elle history written from the cp docstring. Mutation
> testing across five classes of introduced bug confirms the audit
> detects 4/5 directly in the 12-case core; the realtime-passing
> regression is detected only by adversarial probe 11. Caveats:
> - The audit covers `:true`, `[:= N]` (via direct eq, zero-width
>   range, singleton in_set), and `:elle-bridge/untranslatable`
>   shapes, but does not exercise the documented `[:mod m t]`
>   translation — which on inspection is *missing from the bridge
>   despite being listed in the docstring.*
> - Histories ≤ 4 transactions only; pathological long histories
>   with degenerate value distributions can throw cp's
>   `multiple-writes-of-same-value` exception that the bridge does
>   not catch.
> - The realtime sub-claim depends on probe 11 (reverse-time) — the
>   12 boundary cases alone are not sensitive to a missing `:time`
>   in the cp builder.
> - All findings are about the bridge faithfully reflecting cp's
>   semantics; we do not attempt to validate cp itself (see probe
>   8 / RYOW pred-violation, where cp returns strict-ser despite
>   an own-INSERT phantom).

## Specific code changes that would address findings

1. **F1 (mod missing):** in `scripts/elle_bridge/src/elle_bridge/classify.clj`,
   add a `mod` arm to `translate-predicate`:
   ```clojure
   (and (= (first pred-json) "mod")
        (integer? (nth pred-json 1))
        (integer? (nth pred-json 2)))
   [:mod (nth pred-json 1) (nth pred-json 2)]
   ```
   Or, if the project never emits `mod`, remove the docstring claim
   that it is supported (lines 5–6, 12).

2. **Mutation 2 blind spot:** add at least one boundary case to
   `e13_boundary_map.py` whose strongest-consistency verdict
   *flips* between cp-with-realtime and cp-without-realtime — i.e. a
   case where realtime alone changes a `:strict-serializable` into
   `:serializable` or vice versa. Currently the 12 audit cases do
   not include such a flip; the only ones that do are reachable via
   probe 11. Promoting probe 11 (reverse-time) into the main case
   set would make this an explicit guarantee.

3. **F3 defensive check:** validate that every `pr` op in input has a
   corresponding `tid/j` entry in `predicate_reads` (or fail loudly).
   The current silent-default-to-`[]` masks Python-side key-shape
   bugs.

4. **F4 robustness:** wrap the cp `check` call in
   `try+`/`(catch :elle.closed-predicate/multiple-writes-of-same-value ...)` and report
   `{:supported false :reason "history violates cp's unique-(key,value)
   constraint"}` instead of throwing.

5. **Audit hardening:** the run_bridge driver could automatically run
   each mutation class as a regression check (or at minimum, document
   that the audit was last validated by adversarial mutation on
   2026-04-27). Without periodic mutation-validation, the audit's
   deterrent value erodes as the bridge code evolves.

---

**State at end of review:** `git diff b53a11e` is clean (verified by
`git status` reporting "nothing to commit, working tree clean") apart
from this report. classify.clj md5 matches the b53a11e baseline.
