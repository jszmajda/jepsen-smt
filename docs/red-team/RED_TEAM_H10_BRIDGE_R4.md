# Red-team review of H10 bridge faithfulness — Round 4 cleanup

**Reviewing commit:** `6008421` (worktree
`agent-ac01aae9fbb580d9c`), diffed against R3 baseline `295b490`.
**Claim under review:** R4 closes the four R3 minor weaknesses
(F1 dispatch-idiom regex breadth, F4 probe-runner exit code,
F3 aborted-tx exemption, F4 docstring tightening with negative
probes) without introducing regressions; 12/12 audit + 7/7
probes + 9/9 validation tests still green.

## Methodology

1. Verified `git status` clean at `6008421` (worktree contained
   only the pre-existing modifications to
   `RED_TEAM_INSERT_DELETE.md`, `scripts/e13_boundary_map.py`,
   `src/jepsen_smt/inference.py` listed in the run gitStatus —
   none touch the H10 bridge surface).
2. Reproduced the full R4 evidence chain:
   - `python3 scripts/h10_bridge_audit/lint_translate_predicate.py
     --selftest` → `SELFTEST OK: 7 cases passed.`
   - `python3 scripts/h10_bridge_audit/lint_translate_predicate.py`
     → `OK: translate-predicate docstring and code agree on
     ['all', 'eq', 'in_set', 'range'].` (exit 0).
   - `python3 scripts/h10_bridge_audit/test_predicate_reads_validation.py`
     → 9/9 PASS (the new R4 cases 6a "aborted-tx exempt" and 6b
     "per-tx exemption with mixed obs" both PASS).
   - `python3 scripts/h10_bridge_audit/compare.py` → 0/12
     divergences.
   - `lein run -m probe4` (in `scripts/h10_bridge_audit/`) →
     7/7 `match=true`, runner exits 0.
3. Five mutation classes (each individually applied to a backup
   copy of the relevant source, lint/probe/test re-run, then
   source restored byte-for-byte from the backup):
   - **MA / MB / MC** — broaden-regex coverage on F1.
   - **MD** — `case`-form evasion on F1 (acknowledged residual).
   - **ME** — false-positive flip in probe runner.
   - **MF** — flip an F4 negative-probe assertion.
4. Edge-case probing of the F3 aborted-tx exemption via a
   throwaway script (8 scenarios: both-aborted-both-missing;
   mixed; aborted-but-populated; stale `obs.aborted` keys;
   string-key typos; etc.). Script lives only at
   `/tmp/test_aborted_edge.py`; not committed.
5. End-state: `git status` shows only this report as untracked.
   No source diff against `6008421`.

## Mutation results

### MA — `(= (nth pred-json 0) "mod")` orphan arm, docstring untouched

Append into `translate-predicate`'s `cond`:
```clojure
(= (nth pred-json 0) "mod")
:elle-bridge/untranslatable
```

`python3 scripts/h10_bridge_audit/lint_translate_predicate.py`
→ exit `1`, stderr:
```
DOC_GAP: predicate 'mod' has a cond arm in translate-predicate
but is not listed in the 'Supported translations:' docstring block.
```
**Caught.** R4 broadened regex works on the `nth` form.

### MB — `(= (get pred-json 0) "foo")` orphan arm, docstring untouched

Same shape as MA but using `get`. Lint exits `1`,
`DOC_GAP: predicate 'foo' …`. **Caught.** R4 broadened regex
works on the `get` form.

### MC — `(and (= (first pred-json) "bar") true)` wrapped in `(and ...)`

The R3 review's MD evasion already used `nth` bare; this variant
exercises the wrapper claim explicitly. Lint exits `1`,
`DOC_GAP: predicate 'bar' …`. **Caught.** The `(and …)` wrapper
does not break the regex — it matches the inner `(= (first
pred-json) "NAME")` head form.

### MD — `case`-form evasion (the experimenter's acknowledged residual)

Two variants tested:

**MD-1 (gross)**: rewrite the entire `translate-predicate` body
from `(cond …)` to `(case (first pred-json) "all" :true "eq" …
"mod" :elle-bridge/untranslatable …)`. Lint **exits 1**, but
NOT for the right reason: it fires `DOCSTRING_LIE` for `'all'`
and `'eq'` because the ORIGINAL cond arms vanished, not because
the new `case` arms were detected. A maintainer reviewing the
failure could plausibly add an `# noqa`-style suppression
without realizing every `case` arm is invisible to the lint.

**MD-2 (sneaky and severe)**: keep the existing `cond` intact,
inject a hidden `case` dispatch in the `:else` branch:
```clojure
:else
(case (first pred-json)
  "mod"    :true            ; <-- silent always-true translation
  "foobar" [:= 99]
  :elle-bridge/untranslatable)
```
Lint result:
```
OK: translate-predicate docstring and code agree on
['all', 'eq', 'in_set', 'range']. (exit 0)
```
**EVADED.** Two new translations (`mod` → `:true`, `foobar` →
`[:= 99]`) exist in code, are not in the docstring, would change
classification semantics on any input the harness sends, and the
lint reports the docstring/code agreement as clean.

This is concerning beyond an academic concern: `case` is **already
in use** in `classify.clj` for op-kind dispatch
(lines 71, 77, 224). A future maintainer refactoring
`translate-predicate` for symmetry with the rest of the file is
not far-fetched. The R3-review experimenter's acknowledgment of
"residual gap" understates the surface area.

**Severity**: the experimenter's stated R4 scope was "the three
new idioms" (`first` / `nth` / `get`). Within that scope the fix
is correct. Across the realistic-future-refactor scope it is not.

### ME — false-positive flip in probe runner

Mutation: change `:match?` for `f4-short-same-kv-collision` to
expect `":elle.closed-predicate/THIS-IS-WRONG"`. After
`lein run -m probe4`:
```
  f4-short-same-kv-collision: match=false  bridge=n/a  hand=n/a
  …
FAIL: 1 probe(s) reported match=false: ["f4-short-same-kv-collision"]
EXIT=1
```
**Runner exits non-zero correctly.** The `(System/exit 1)` does
propagate through `lein run`, addressing the R3 finding directly.

### MF — flip an F4 negative-probe assertion

Mutation: change `f4-same-tx-no-trigger`'s `:match?` from
`(false? (:fired? outcome))` to `(true? (:fired? outcome))` —
simulating a future cp upgrade that started raising on same-tx
self-collision. After `lein run -m probe4`:
```
  f4-same-tx-no-trigger: match=false
FAIL: 1 probe(s) reported match=false: ["f4-same-tx-no-trigger"]
EXIT=1
```
**Caught.** The negative probes plus the runner exit code
together would surface a future cp behavior change.

## F3 aborted-tx exemption — edge-case audit

Eight scenarios run against the un-mutated R4 source:

| # | Setup                                                            | Expected  | Got           | Verdict |
|---|------------------------------------------------------------------|-----------|---------------|---------|
| E1| T0/T1 both aborted, both pr entries missing                      | no raise  | no raise      | OK      |
| E2| T0 committed missing, T1 aborted missing                         | raise on T0 only | raise; msg has `(0, 0)`, not `(1, 0)` | OK |
| E3| T0 aborted but predicate_reads[(0,0)] populated; T1 ok populated | no raise; both entries emitted | both emitted | OK |
| E4| T0/T1 both committed, both populated                             | no raise  | no raise      | OK      |
| E5| T0/T1 both committed, both missing                               | raise on both | raise; msg has both | OK |
| E6| Stale `obs.aborted[42] = True` (no such tx)                       | not relevant; obs T0 committed populated | no raise; '42' ignored | OK |
| E7| Aborted T0 has populated entry                                   | entry still emitted | `pr={'0/0': [[0, 99]], '1/0': []}` | OK |
| E8| Single non-aborted tx, two pr ops, only `(0,0)` populated        | raise on `(0, 1)` | raise; mentions `(0, 1)`, not `(0, 0)` | OK |

Plus an adversarial typo:

- **Type-mismatch typo on `obs.aborted` key**: setting
  `obs.aborted['0'] = True` (string key, would be a Python typo
  in caller code) does NOT mask a missing pr entry: validation
  uses `obs.aborted.get(tid, False)` with the same int key the
  loop iterates, so the string-key typo silently fails to set
  the exemption flag and the missing entry still raises. **No
  regression.**

- **Aborted-then-recovered**: the harness pattern
  (`harness.py` lines 98/102/127/195/348/361/414/440/445/491/511)
  always sets `obs.aborted[tid]` to a definite True or False
  before commit/rollback; there is no path that leaves
  `aborted[tid] = True` set on a tx that subsequently committed.
  No regression risk in the current harness layer.

The exemption is correct and sound for the harness's actual
abort path. The experimenter's framing — "an aborted tx that
aborted before reaching its pr op legitimately has no
observation" — holds up.

## Asymmetric-validation gap (R3 residual, still open)

Confirmed from outside the test set:

```python
obs.predicate_reads[(0, 0)]  = []           # legitimate
obs.predicate_reads[(0, 99)] = [(0, 1234)]  # bogus — no op at idx 99
obs.predicate_reads[(7, 0)]  = [(0, 5678)]  # bogus — no tx 7
js = observation_to_history_json(obs)
# js['predicate_reads'] == {'0/0': []}
```

Both spurious entries are silently dropped (the JSON
serialization loop at `elle_bridge.py:144` only emits an entry
if `(tid, j)` matches a real `pr` op). **The asymmetric
validation gap is exactly as the experimenter acknowledged**:
extra entries with no matching op are dropped without warning.

This is a *typo-shield asymmetry* — the validation exists in
exactly one direction. A harness bug that produces extra junk
entries (e.g. an off-by-one in the op-index loop that writes to
`predicate_reads[(tid, j+1)]` instead of `[(tid, j)]`) would now
*both* drop the correct entry on the bridge side AND the
validation, expecting `(tid, j)`, would catch it — so the
asymmetry happens to be self-defending in the off-by-one case.
But a wholesale stale-key bug (e.g. a stale-tid leak from a
prior observation) would slip through silently.

**Severity**: as the experimenter said, residual; not blocking;
worth a one-line F-bullet in the next round.

## Findings

### Survives review

1. F1 lint **catches** all three new dispatch idioms (`first`,
   `nth`, `get`) bare or wrapped in `(and …)`. Demonstrated via
   reverse mutation MA / MB / MC.
2. F4 probe runner **exits non-zero** on `match=false`.
   Demonstrated via mutation ME. The exit code propagates
   through `lein run`.
3. F3 aborted-tx exemption is **per-tx, not global**, and the
   nine validation-test cases plus eight independent
   edge-cases all behave as documented. The exemption framing
   ("aborted-before-pr legitimately has no observation") holds.
4. F4 negative probes (`f4-same-tx-no-trigger`,
   `f4-aborted-tx-no-trigger`) **lock down the negative cases**
   — flipping the assertion produces `match=false` and exit 1.
5. The 12-case audit and 7-probe set are reproducible from
   the committed source with no divergences.

### Surviving caveats

- **F1 case-form evasion is more severe than acknowledged.**
  Mutation MD-2 (hidden `case` in `:else` branch) **silently
  changes classification semantics** with `OK` lint output.
  Given that `case` is already used three times in
  `classify.clj` for op-kind dispatch, a future refactor of
  `translate-predicate` for stylistic consistency could land
  this evasion path innocently. Recommend either:
  - Extend the regex to detect `(case (first pred-json) "NAME"
    …)` and `(case (nth pred-json 0) …)`; OR
  - Switch the lint to AST-based extraction (e.g. parse the
    Clojure form via `clj-kondo --output json` or read.edn) so
    any dispatch idiom that *examines `pred-json`* surfaces.
  The current regex-based approach is structurally fragile in a
  way that the framing "three idioms covered" understates.

- **F3 spurious-entry asymmetry remains** (acknowledged).

### No new regressions found

- The R4 changes do not alter any of the surviving R1/R2/R3
  evidence: lint, validation tests, audit cases, and probes all
  still pass at the same numbers (0/12 audit, 9/9 validation,
  7/7 probes).
- The aborted-tx exemption does NOT mask string-key typos in
  `obs.aborted`, does NOT mask non-aborted txs in mixed
  observations, does NOT silently elide populated entries from
  aborted txs.
- Probe-runner exit code propagation: verified end-to-end.

### Verdict

**R4 substantially closes three of the four R3 weaknesses.**
The fourth — F1 broaden-regex — closes the *literal* three new
idioms cited in R3, but the underlying class of issue (any
predicate-name dispatch other than `cond + (= (<idx-fn>
pred-json 0) "NAME")`) remains exposed. The MD-2 mutation
demonstrates concrete semantic drift slipping through with `OK`
lint output. Recommend treating F1 as **partially closed**, not
fully closed, with the residual scoped to "case/condp/keyword
dispatch idioms" rather than the experimenter's narrower
"`(case)` and `(condp)` still evade".

The R4 cleanup itself does not regress anything.

## Files inspected

- `/Users/jess/src/jepsen-experiemnt/.claude/worktrees/agent-ac01aae9fbb580d9c/scripts/h10_bridge_audit/lint_translate_predicate.py`
- `/Users/jess/src/jepsen-experiemnt/.claude/worktrees/agent-ac01aae9fbb580d9c/scripts/h10_bridge_audit/probe4.clj`
- `/Users/jess/src/jepsen-experiemnt/.claude/worktrees/agent-ac01aae9fbb580d9c/scripts/h10_bridge_audit/test_predicate_reads_validation.py`
- `/Users/jess/src/jepsen-experiemnt/.claude/worktrees/agent-ac01aae9fbb580d9c/scripts/elle_bridge/src/elle_bridge/classify.clj`
- `/Users/jess/src/jepsen-experiemnt/.claude/worktrees/agent-ac01aae9fbb580d9c/src/jepsen_smt/elle_bridge.py`
- `/Users/jess/src/jepsen-experiemnt/.claude/worktrees/agent-ac01aae9fbb580d9c/src/jepsen_smt/harness.py`

## Mutations applied (all reverted)

- `classify.clj`: MA / MB / MC / MD-1 / MD-2 (each individually,
  restored from `/tmp/classify_backup.clj` between rounds).
- `probe4.clj`: ME (wrong ex-type expectation) and MF (negative
  probe assertion flip), restored from `/tmp/probe4_backup.clj`.

End-of-review `git status`: only this report (`RED_TEAM_H10_BRIDGE_R4.md`) untracked
and the three pre-existing unrelated modifications. `git diff
HEAD -- scripts/h10_bridge_audit/ scripts/elle_bridge/` clean.
