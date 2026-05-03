# Red-Team Review: H15 VSet (Round 3)

**Reviewer role:** hostile context-free critic.
**Subject:** commit `316db12` ("H15 R3 cleanup: HYPOTHESES.md mislabel,
dup-key bug, K=() guard"), branch `worktree-agent-a241650f787fdbe11`,
worktree `/Users/jess/src/jepsen-experiemnt/.claude/worktrees/agent-a241650f787fdbe11`.
**Goal:** falsify the experimenter's claim that the three R2 minor
findings (HYPOTHESES.md mislabel, dup-key bug, K=() corner) are
genuinely closed.

## TL;DR

The R3 cleanup **survives the adversarial pass**. Each of the three
fixes is correctly scoped, behaviourally tight, mutation-detectable,
and consistent across the closely related code paths. One residual
observation (similar `dict(rows)` patterns elsewhere in the codebase)
is noted but is out of H15's scope and does not contradict any R3
claim. No new findings of soundness severity.

## Reproduction (baseline)

```
$ source /Users/jess/src/jepsen-experiemnt/.venv/bin/activate
$ python scripts/h15_vset_demo.py        # Demos 1–6 all PASS
$ python scripts/h15_vset_property.py
  A1 forced_value soundness: PASS
  A2 initial_zero observable: PASS
  A3 open-K complete=True raises: PASS
  R3 duplicate-key rows agreement: PASS
  R3 K=() complete=True raises:    PASS
  Summary: 29 in-scope cases, 19 out-of-scope.
  PASS: 29   FAIL: 0
```

Numbers match the experimenter's reported "6/6 demos + 5/5 regressions
+ 29 in-scope corpus" exactly.

## Audit 1 — HYPOTHESES.md labels vs RED_TEAM_H15_VSET.md (R1)

The R3 commit replaces the old parenthetical
`A4/A6/A8 (open-K ForAll, recursion, mod predicate)` with an item-by-
item disposition. Cross-checking each label against the canonical R1
report:

| Label | HYPOTHESES.md text | RED_TEAM_H15_VSET.md (lines 102–183) | Match? |
|------:|--------------------|--------------------------------------|:------:|
| A4 | `cross_snapshot_intersect` referenced-but-not-implemented; cosmetic | A4 — `cross_snapshot_intersect` is referenced in error message but never implemented (line 102) | YES |
| A5 | parallel-solver framing gap, scoped via property test docstring | A5 — Cross-validation against `inference.check_si`; **framing gap** (line 108, 118) | YES |
| A6 | RecursionError at long intersect chains; ~N=1000 limit | A6 — Composition stress: AST is recursive, not flat; **RecursionError at N=1000** (line 131) | YES |
| A8 | mod/like predicate vocabulary missing | A8 — Aphyr's `WHERE v % 2 = 0` requires explicit enumeration (line 155) | YES |
| A9 | `universal_emptiness_check(K=None)` answers weaker "predicate satisfiable" question | A9 — `universal_emptiness_check` with `key_universe=None` answers a weaker question (line 170) | YES |

The relabel is honest: the old text mis-matched A4 to "open-K ForAll"
when A4 is actually the cosmetic `cross_snapshot_intersect` reference,
and A9 is the open-K ForAll concern. Confirmed by reading both files
side-by-side. **Audit 1: passes.**

## Audit 2 — Duplicate-key fix uniformity

Both `row_validity_via_vset` (lines 51–100 of
`scripts/h15_vset_property.py`) and `row_validity_via_python` (lines
103–119) now run the identical short-circuit:

```python
seen: dict = {}
for (k, v) in rows:
    if k in seen and seen[k] != v:
        return False
    seen[k] = v
```

**Could a case slip through where one dedups and the other doesn't?**
No. The two checkers use the same short-circuit literally. The vset
path then calls `narrow(tuple(seen.items()), …)` on the deduped list;
the python path then evaluates `py_eval` on the original rows (after
the short-circuit returns). Both reach the same answer because:
- conflicting dups → both return False before any further work
- identical dups → both pass through (seen.items() == identical-set;
  py_eval is row-wise idempotent on identical rows)

**Adversarial dup-key cases run live**:

| pred | rows | py | vset | agree |
|------|------|:--:|:----:|:-----:|
| (all) | [(0,5),(0,5),(0,7)] | False | False | YES |
| (all) | [(0,5),(1,9),(0,7)] | False | False | YES |
| (all) | [(0,5),(1,9),(0,5),(1,10)] | False | False | YES |
| (eq v 5) | [(0,5),(0,7)] | False | False | YES |
| (eq v 7) | [(0,5),(0,7)] | False | False | YES |

The mixed identical-and-conflicting case `[(0,5),(0,5),(0,7)]` (which
the experimenter's regression doesn't explicitly exercise) is handled
correctly because the loop hits the conflict on the third row.

**Audit 2: passes.**

## Audit 3 — Detection-power test on dup-key fix

Reverted `row_validity_via_vset` to the pre-R3 body (`forced =
{k: v for (k, v) in rows}`, `n = vs.narrow(rows, complete=False)`)
and `row_validity_via_python` to the bare `all(py_eval(...))`.
Re-ran property test:

```
R3 duplicate-key rows agreement: FAIL
  REGRESSION sub-case (a): conflicting dup rows
  py=True, vset=False, want both False
```

The regression detects the revert immediately on sub-case (a)
(`pred=(all), rows=[(0,5),(0,7)]`). **Audit 3: passes.** Fix restored.

## Audit 4 — Detection-power test on K=() fix

Removed lines 364–381 of `src/jepsen_smt/vset.py` (the entire
`if complete and self.key_universe is not None: …` block). Re-ran
property test:

```
R3 K=() complete=True raises: FAIL
  REGRESSION (a): K=() complete=True with rows=[(0,7)]
  did not raise ValueError
```

The regression detects the revert immediately on sub-case (a).
**Audit 4: passes.** Fix restored.

## Audit 5 — Adversarial K=() / OOR cases

| K | rows | complete | result | OK? |
|---|------|----------|--------|:---:|
| () | [(-1, 5)] | True | ValueError | YES |
| (0,) | [(0,5),(0,5)] | True | consistent=True | YES |
| (0,) | [(0,5),(0,7)] | True | consistent=False (UNSAT-detected by solver, no raise) | YES |
| () | [] | False | consistent=True | YES |
| (0,1) | [(2, 7)] | True | ValueError | YES |
| (0,1) | [(0,5),(2,7)] | True | ValueError | YES |
| () | [(0, 5)] | False | consistent=True | YES |
| () | [(0.5, 5)] | True | ValueError | YES |

Notes:
- Negative-key, float-key, and mixed in-universe + out-of-universe
  all correctly raise under `complete=True`.
- Duplicate of an in-universe key with conflicting values does NOT
  raise (R3 fix is only the universe check); rather, the solver's
  contradictory `value(0)==5 ∧ value(0)==7` constraints render
  the narrowing UNSAT, and `is_consistent()` returns False. This is
  the right behavior: the universe check is for caller intent
  ("which keys exist"); duplicate-key conflict in observation is a
  data-validity question that the solver naturally surfaces.
- `complete=False` correctly bypasses the universe check (consistent
  with the documented contract that presence-only narrowing does not
  promise the universe is complete).

**Audit 5: passes.**

## Audit 6 — Property-test mutation: are agreements load-bearing?

Mutated `Narrowing.is_consistent` to invert (`return ... != z3.sat`).
Re-ran property test:

```
case #45 (OOR-key in pred-result (lattice inversion)):
  E13=(none), VSet=INVAL, PyGT=VALID
  detail: row-validity divergence between VSet and Python ground truth
Round-1 regression check FAILED.
```

Multiple in-scope cases would diverge under the mutation. The
property test is genuinely load-bearing — agreements aren't trivially
satisfied. **Audit 6: passes.** Mutation reverted.

## Audit 7 — Cross-check disposition consistency for OOR

The R3 fix targets `narrow(complete=True)`. Could a "point-read with
OOR key" path bypass the same guard?

- `Narrowing.admits(k, v)` (line 549) does not re-check
  `key_universe`. It is a query method on an already-built Narrowing,
  not an alternative narrowing path. The Narrowing's solver already
  contains the universe constraints (closure clauses for each
  `key_universe` element); calling `admits(2, 7)` on a `K=(0,1)`
  Narrowing pushes `value_at(2)==7` onto the solver and asks
  satisfiability. Since key 2 is not constrained to be in the
  universe at the solver level (the universe constraints are
  per-key conjunctions, not a "k must be in K" universal), the
  solver returns SAT.
- Verdict: this is a **query semantics** issue (admits answers
  "is this satisfiable in any extension of the snapshot") not a
  bypass of the R3 narrowing guard. Mentioning it for completeness;
  not a finding. The R3 disposition explicitly documented its scope
  as "narrowing API misuse"; admits is outside that scope.

**Audit 7: passes.**

## Residual observation (out of H15 scope, no finding)

`grep -rn "dict(.*rows\|{k: v for" src/ scripts/` shows multiple
`observed_by_key = dict(rows)` patterns elsewhere:

- `src/jepsen_smt/inference.py` lines 364, 516, 847, 1069
- `src/jepsen_smt/counting.py` lines 228, 496

These are E13 / counting paths, not H15 VSet code. They have the
same potential pattern of silently collapsing duplicate keys to the
last value. **Whether they suffer a parallel bug is out of scope for
this R3 review** (R3 is scoped to H15 only), but it's a "related-code
audit candidate" that the experimenter may want to file as a separate
follow-up. This does not contradict any R3 claim.

## Final state

```
$ git diff --stat 316db12
(empty — clean)
```

All mutations reverted. No edits to the experimenter's branch
beyond this report file.

## Verdict

**The R3 cleanup genuinely closes all three R2 minor findings.**

1. HYPOTHESES.md labels (A4/A5/A6/A8/A9) accurately match the
   canonical R1 report.
2. The duplicate-key fix is uniform across both checkers, exactly
   handles the R2 witness, and correctly handles mixed identical/
   conflicting duplicates not in the explicit regression.
3. The K=() guard correctly rejects all adversarial OOR cases
   (negative key, mixed in/out universe, single OOR, float key)
   under `complete=True`, and correctly admits the documented
   bypass cases (`complete=False`, empty rows).

Both R3 fixes are mutation-detectable: reverting either causes the
corresponding regression to fail loudly. The property test as a whole
is load-bearing: a deliberate semantic mutation in `is_consistent`
fails in seconds.

The HYPOTHESES.md claim that R1/R2 findings are dispositioned with
explicit out-of-scope items can stand. **R3 is closed for H15.**
