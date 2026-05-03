# H10 — Bridge faithfulness audit

**Hypothesis:** The closed-predicate bridge translation is faithful — no
Elle-side bugs introduced by our translation that bias the comparison
toward E13.

**Status: SUPPORTED.** 12 hand-driven Elle baselines and 12 adversarial
probes all matched the bridge's output. The 2026-04-26 realtime-passing
fix appears intact. No translation bugs found.

**Round 3 update (2026-04-27).** R2's red-team review
(`RED_TEAM_H10_BRIDGE_R2.md`) found that the R2 cleanup left F1, F3,
F4 framing claims hollow. R3 disposition:
- **F1 regression guard** — `scripts/h10_bridge_audit/lint_translate_predicate.py`
  cross-checks `translate-predicate`'s docstring against its `cond`
  arms. Catches R2's M1 (re-add `[:mod m t]` to docstring) directly.
- **F3 harness-side validation** — `observation_to_history_json` in
  `src/jepsen_smt/elle_bridge.py` raises `PredicateReadShapeError`
  when a `pr` op has no matching `predicate_reads` entry (default
  validate=True; opt-out for probes that need silent default).
  `scripts/h10_bridge_audit/test_predicate_reads_validation.py`
  exercises 6 paths.
- **F4 honest restatement** — namespace docstring in classify.clj now
  says "trigger is same-(key, value) collision in cp's processing,
  NOT history length; N=2 is sufficient." New probe
  `probe-f4-short-same-kv-collision` in probe4.clj empirically
  demonstrates the N=2 trigger.
- **F5b stale comment fix** — probe4.clj line 156-160 corrected.

R3 audit re-run: 12/12 boundary cases match; 5/5 probes match.

**Round 2 update (2026-04-27).** R1's red-team review (`RED_TEAM_H10_BRIDGE.md`)
flagged four robustness/doc issues (F1, F3, F4, F5). R2 disposition:
- **F1 (doc drift, `[:mod m t]`):** docstring fixed in `classify.clj` —
  `[:mod m t]` removed from the supported-predicates list and replaced
  with an explicit note that cp accepts it natively but the bridge does
  not translate it (so a future workload would see it routed to
  `:elle-bridge/untranslatable`). Doc/code now consistent.
- **F3 (silent-default to `[]`):** documented in the `cp-mops-for-tx`
  docstring; bridge keeps the silent default (rejection is harness-side
  responsibility, not bridge-side — `[]` is a legitimate observation).
  Two new probes (`f3a-missing-pr-entry-consistent`,
  `f3b-multi-missing` in `probe4.clj`) explicitly verify the default
  produces verdicts indistinguishable from explicit-empty input.
- **F5 (double-INSERT same key in same tx):** documented as bridge
  passthrough; harness/skeleton layer is the correct place to reject
  input shape. New probe `f5a-double-insert-same-key` verifies the
  bridge's passthrough is faithful to cp (both return strict-ser, no
  anomaly); new probe `f5b-double-insert-cross-tx` covers the
  cross-tx variant for symmetry. Both match hand-coded baselines.
- **F4 (`:multiple-writes-of-same-value` exception passthrough):** not
  fixed in R2; punted to a future hardening pass since it requires
  catching a Clojure exception class in subprocess output and the
  exception only fires on long degenerate histories the project
  doesn't currently emit. Documented as a known limitation.

Original 12-case audit re-run after R2 changes: **12/12 still match.**
F3/F5 probes (4 new): **4/4 match hand-coded baselines.**

## Method

For each curated case I produced two independent verdicts:

- **Bridge**: feed the JSON the harness produces to
  `elle_bridge.classify` (the production bridge), capture the
  `pretty-result` and `pretty-cp-result` outputs.
- **Hand-driven**: write the equivalent Elle history from scratch in
  `handcrafted.clj` — using `[:r :k0 v]`, `[:rp :true {:k0 v}]`,
  `[:insert :k0 v]`, `[:delete :k0]`, etc. — and call `elle.rw-register/check`
  and `elle.closed-predicate/check` directly.

The hand-coded path **does not** use any of the bridge's translation
functions. It is intended to be what an Elle user reading the
closed-predicate docstring would write themselves.

A second pass (`probes.clj`, `probe2.clj`, `probe3.clj`) targets specific
translation choices: predicate canonicalization, init-key inference,
duplicate-predicate routing, abort handling, time strip / reverse / chain.

## Cases (12 from the boundary corpus)

| Case | Expected | Bridge rw | Hand rw | rw match | Bridge cp | Hand cp | cp match |
|------|----------|-----------|---------|----------|-----------|---------|----------|
| membership-phantom (eq) | rc | s-ser | s-ser | OK | rc | rc | OK |
| value-phantom (all) | rc | s-ser | s-ser | OK | ser | ser | OK |
| phantom (neq) | rc | s-ser | s-ser | OK | untranslatable | untranslatable | OK |
| RYOW predicate | s-ser | s-ser | s-ser | OK | untranslatable | untranslatable | OK |
| aborted predicate reader | s-ser | s-ser | s-ser | OK | s-ser | s-ser | OK |
| insert-phantom | rc | s-ser | s-ser | OK | rc | rc | OK |
| delete-phantom | rc | s-ser | s-ser | OK | rc | rc | OK |
| concurrent-INSERT both saw empty | rc | s-ser | s-ser | OK | rc | rc | OK |
| delete-removes-from-pred-result | s-ser | s-ser | s-ser | OK | s-ser | s-ser | OK |
| INSERT-DELETE-INSERT-NULL (rt forces last) | ser | s-ser | s-ser | OK | ser | ser | OK |
| pred-read missing-row (rt T0<T1) | ser | s-ser | s-ser | OK | ser | ser | OK |
| S2-shape DELETE pred=all sequential | s-ser | s-ser | s-ser | OK | s-ser | s-ser | OK |

**12/12 strongest-consistency match. Anomaly types also match across
all cases (verified in compare.py).** rw-register reports
`:empty-transaction-graph` exactly when the bridge does. cp reports
identical anomaly sets including `:G-single`, `:G1c-realtime`,
`:G-single-item-realtime`, `:G-single-realtime`, `:strong-PL-2-cycle-exists`.

## Adversarial probes (12 additional)

| Probe | Question | Result |
|-------|----------|--------|
| 1 | Does `range,v,N,N` canonicalize to `[:= N]` faithfully? | YES — both routes give s-ser |
| 2 | Does singleton `in_set,v,[N]` canonicalize to `[:= N]` faithfully? | YES — both routes give s-ser |
| 3 | Does the bridge's auto-init match a hand-coded init? | YES — both rc, both report `[:G-single :strong-PL-2-cycle-exists]` |
| 4 | Same predicate twice in same tx, distinct result-sets — routing correct? | YES — both s-ser |
| 5 | Is `realtime-graph` load-bearing for cp's verdicts? | NO on this case (cp's VSet inference catches the cycle without realtime). Not a bridge bug. |
| 6 | Aborted tx with predicate-read: encoding correct? | YES — both s-ser |
| 7 | Concurrent-INSERT with overlapping start_ns/commit_ns | YES — both rc, both report `:G-single` |
| 8 | RYOW pred-violation (T0 inserts then sees empty match) | Both report s-ser. cp does not catch this internally — its `pred-read-miss-cases` only fires when *every* known version matches; `:elle/unborn` never matches, so the miss is silent. Bridge faithful to cp's semantic; cp's semantic itself is the limitation, not the bridge. |
| 9 | Missing entry in `predicate_reads` defaults to `[]` | YES — both `:snapshot-isolation` |
| 10 | Time-strip baseline (no `start_ns`/`commit_ns`) | Both `:serializable` (BEGIN-all-then-COMMIT-all fallback) |
| 11 | Reverse times so T1 < T0 in real-time | Both `:strict-serializable` — bridge correctly toggles realtime |
| 12 | 4-tx real-time chain (INSERT-DELETE-INSERT-NULL) | Both `:serializable` with `:G-single-item-realtime` |

**12/12 probes match.** Probes 5 and 8 are not bridge bugs — they're
properties of `elle.closed-predicate` itself that the bridge faithfully
exposes. Probe 11 is the strongest evidence that the realtime-passing
fix from 2026-04-26 is still intact: reversing times flips the verdict.

## Limitations / things this audit doesn't establish

1. **Untranslatable predicates aren't audited** — by definition. The
   bridge silently degrades `neq`, `gt`, `lt`, arbitrary `range`,
   non-singleton `in_set` to `untranslatable`, and the cp side is
   skipped. We can't audit faithfulness of paths that aren't taken.
   But we *can* and did verify that the bridge correctly reports
   `untranslatable` (probes 1–2 confirm canonicalization is faithful
   for the borderline cases).

2. **The audit covers ≤4-tx histories.** Larger histories may exercise
   translation edge cases (e.g. the `pr-key` collision when
   `tid/op_idx` strings clash) that we didn't probe.

3. **The audit doesn't probe rw-register options.** Per
   RED_TEAM_E13_CORPUS, the bridge enables `:sequential-keys?
   :wfr-keys?` for rw-register. With those options swapped, the rw
   verdicts can shift. This audit accepts the bridge's option choices
   as fixed; H10 is about translation faithfulness given those options.

4. **Closed-predicate's own semantic limitations propagate through the
   bridge.** Probe 8 surfaces one: cp's pred-read-miss requires
   *every* known version to match, which `:elle/unborn` never does, so
   own-INSERT RYOW violations are silent. That's a cp limitation, not
   a bridge limitation, but it does mean the bridge can never report
   anomalies cp itself doesn't.

## Conclusion

The bridge translation is faithful to within the scope I tested:
strongest-consistency verdicts and anomaly-type sets match exactly
between bridge and hand-coded Elle on 12 boundary cases plus 12
adversarial probes. The realtime-passing fix from 2026-04-26 is
preserved — probe 11 confirms time reversal correctly flips the
strict-serializable verdict. No new bridge bugs surfaced.

**Honest qualification:** this audit speaks to faithfulness of the
*bridge*, not to whether closed-predicate itself produces the right
verdict. The bridge can only be as accurate as cp; in cases like
intra-tx RYOW pred-violation (probe 8), cp returns
`strict-serializable` where E13 (and arguably correctness) says
`(none)`. That gap is not a bridge bug — it's a cp limitation that
H10 explicitly excludes.

## Artifacts

- `scripts/h10_bridge_audit/run_bridge.py` — driver that selects 12
  curated cases from `e13_boundary_map.py` and writes
  `bridge_verdicts.json` plus per-case JSON fixtures.
- `scripts/h10_bridge_audit/handcrafted.clj` — hand-driven Elle
  baselines for the 12 cases.
- `scripts/h10_bridge_audit/probes.clj`, `probe2.clj`, `probe3.clj` —
  12 adversarial probes targeting specific translation paths.
- `scripts/h10_bridge_audit/probe4.clj` — Round 2 robustness probes
  for F3 (missing-pr-entry default) and F5 (double-INSERT same key),
  plus Round 3 F4 trigger demo. 5 probes; 5/5 match.
- `scripts/h10_bridge_audit/lint_translate_predicate.py` — R3 F1
  regression guard. Lints `translate-predicate`'s docstring against
  its `cond` arms.
- `scripts/h10_bridge_audit/test_predicate_reads_validation.py` — R3
  F3 regression probe. Locks down `observation_to_history_json`'s
  strict validation (default) and opt-out paths.
- `scripts/h10_bridge_audit/compare.py` — diff bridge vs hand
  verdicts, including anomaly types.
- `scripts/h10_bridge_audit/{bridge,handcrafted,probes,probes2,probes3}_*.json` —
  raw verdict outputs for review.
