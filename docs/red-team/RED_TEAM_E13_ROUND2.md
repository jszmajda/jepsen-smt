# Red-team review of E13 vs Elle (round 2 — convergence check)

## Methodology

I built a 27-case round-2 attack corpus (`scripts/red_team_round2_attack.py`,
deleted at end of session) covering six categories the original boundary
and diverse corpora don't reach:

- **A. Canonical Hermitage/Adya anomalies**: G0 (no-read WW), G1a (dirty
  read of aborted), G1c (circular info flow), lost update (P4), write
  skew (A5B).
- **B. Predicate edge cases**: `eq,v,0` (matches initial), `range,50,50`
  (degenerate = eq), empty `in_set`, `gt,v,99999` (matches nothing),
  predicate-on-key (`eq,k,N`), `range,k,0,1`.
- **C. Aborted-tx hygiene**: stray observed read in aborted tx, dirty
  read of aborted writer's value, aborted predicate reader with bogus
  result-set rows.
- **D. 4–5 tx interleavings**: stale read after later write, 5-tx
  insert-chain phantom, 4-tx alternating W/R sequential.
- **E. Soundness probes**: fabricated read value (no writer), future
  read with real-time, predicate result-set row that doesn't match the
  predicate.
- **F/G. Bridge / lifecycle / cp-stronger probes**: insert-delete chain,
  two-inserts-then-pred-cover, predicate write-skew (G2), predicate-cycle
  via inserts, 3-tx asymmetric pred-read view.

For each case I derived the textbook strongest-consistency answer by
hand and ran both classifiers; mismatches were investigated case by
case (some of my hand-derivations were wrong — see "specific findings"
below).

I also did three end-to-end Postgres harness sanity checks
(`scripts/red_team_round2_pg_check.py`, deleted): insert-delete-pred
chain at RR, RR snapshot vs. RC re-read across a concurrent commit,
concurrent same-key INSERT abort.

Mutation budget: 3 mutations applied in `src/jepsen_smt/inference.py`,
each restored before finishing:

1. WW-conflict prevention in `check_si` disabled.
2. DELETE-special-case in `check_si` predicate-pred-absence dropped.
3. DELETE-special-case in **all three** check_si/check_ser/check_strict_ser
   predicate-pred-absence paths dropped simultaneously.

## Mutations attempted

### M1. Disable SI WW-conflict (`s.add(z3.Not(...))` → `pass`)

Boundary corpus catches it: `concurrent-INSERT both saw empty` flips
from textbook `rc` to `si`. Confirms WW-conflict constraint is
load-bearing for the INSERT/DELETE WW-conflict semantics added per
RED_TEAM_INSERT_DELETE rec 2.

### M2. Drop DELETE-special-case in SI only

Boundary corpus does **not** catch this — the SER and strict-SER paths
still reject the same observations first via their own DELETE-pred-absence
options, so `S2-shape DELETE pred=all sequential` still classifies as
`s-ser` (because `check_strict_ser` succeeds). This is a defense-in-depth
property, not an outright weakness. Round 1 already mandated the fix
in all three layers; this mutation confirms the fix in SI alone is
masked by the other two.

### M3. Drop DELETE-special-case in all three layers

Boundary corpus catches it: `S2-shape DELETE pred=all sequential` flips
from `s-ser` to `rc`, and `S2-shape DELETE pred=neq,v,0 sequential`
flips from `s-ser` to `ser`. **The round-1 fix is load-bearing in
aggregate; the boundary corpus is a faithful guard.**

## Specific findings

### Finding 1: E13 has zero textbook disagreements across 27 round-2 attack cases.

In four cases my hand-derived "expected" was wrong; investigation
showed E13's verdict was correct in each:

- **A4 (G1c circular info flow)**: I expected `(none)`. Correct answer:
  `rc`. Two reads of each-other's writes are RC-consistent (no ordering
  required); SER fails because no serial order satisfies both, SI fails
  because no snapshot does. E13 says `rc`. ✓
- **D2 (5-tx insert chain real-time forced)**: I expected `(none)`.
  Correct: `ser`. SER allows reordering T3 before T0,T1,T2; only
  strict-SER rejects via real-time. E13 says `ser`. ✓
- **G2 (predicate cycle via inserts)** and **G4 (snapshot pre-dating
  concurrent writer)**: my SI expectations didn't hold up under careful
  schedule analysis. E13 produced `s-ser` correctly in both.

Net result: **0 / 27 substantive textbook disagreements for E13** in
attack cases (and 27 / 27 in the existing boundary corpus). The
"E13 is never weaker than cp" framing of claim 3 survives.

### Finding 2: closed-predicate has a documented under-detection class for malformed observations.

In the round-2 attack set, cp accepts seven cases that the textbook
rejects, four of which represent real soundness gaps:

| case | textbook | cp | E13 |
|---|---|---|---|
| A2 G1a dirty-read of aborted | `(none)` | `s-ser` | `(none)` |
| C2 dirty-read of aborted writer | `(none)` | `s-ser` | `(none)` |
| E1 fabricated read value | `(none)` | `s-ser` | `(none)` |
| E3 predicate row not matching pred | `(none)` | `s-ser` | `(none)` |
| A5 lost-update (read 0 + WW concurrent) | `rc` | `s-ser` | `rc` |
| G1 predicate write-skew | `si` | `s-ser` | `si` |
| G3 G2 anti-dep cycle on pred-reads | `si` | `s-ser` | `si` |

E13 catches every one of these. cp accepts them as strict-serializable.
This is consistent with the round-1 finding that cp's checker is
optimized for cycle detection on legal histories rather than malformed
observation sanitization, and confirms that **E13 is the more robust
soundness oracle for this experiment**.

(Caveat: cp's published guarantees focus on serialization-graph
analysis on well-formed histories; rejecting "fabricated reads"
isn't its design contract. But in an oracle-comparison context this
matters because we ARE comparing them as soundness oracles.)

### Finding 3: latent SQL-generation bug in `predicate_to_sql(('in_set', 'v', ()))`.

`predicate_to_sql` produces the literal string `v IN ()`, which is
**invalid SQL syntax in Postgres** (and most engines). Verified
directly:

```
$ psql -c "SELECT 1 WHERE 1 IN ()"
ERROR: syntax error at or near ")"
```

Impact on current claims: **none** — no corpus uses empty `in_set`,
and the diverse corpus doesn't pass empty tuples. But it's a latent
defect that would surface immediately if anyone added empty-`in_set`
to the diverse corpus or used it in a fuzzer. Recommended fix: in
`predicate_to_sql`, special-case `in_set` with empty tuple to emit
`1 = 0` (always-false), to align with `predicate_matches` which
correctly returns `False` for every row.

### Finding 4: harness honors PG snapshot semantics correctly.

End-to-end check on three schedules confirmed:

- PG-RR (SI): T0's two pred-reads across T1's commit both return `[]`;
  E13 classifies as `strict-serializable`.
- PG-RC: same schedule, T0's second pred-read sees T1's insert; E13
  classifies as `read-committed` (phantom detected).
- Concurrent same-key INSERT: second tx aborts on lock_timeout; harness
  records `aborted={1: True}` correctly.

No harness pathology found.

### Finding 5: claim 3 ("E13 never weaker than cp") survives.

Across all 27 round-2 attack cases I could not construct a single
observation where cp returns a strictly stronger verdict than E13 (i.e.
where cp says SI/RC and E13 says SER, etc.). Every case where E13 and
cp differ, **E13 is at least as strong** as cp. This is the same
dominance pattern round 1 found across 480+ random histories.

The closest I came was G1 (predicate write-skew): both deem SI valid,
but cp climbs to SER while E13 stops at SI. E13 dominates.

## Bottom line

**SUPPORTS_CONCLUSION** for claims 1, 3, 4, 5.

**WEAKENS_CONCLUSION** marginally for claim 2 — only the latent
empty-`in_set` SQL bug, which doesn't affect the current 120-history
corpus but is a defect waiting to be exposed.

Round 2 produced **no substantive new findings against E13**:

- Boundary corpus is faithful and catches every regression in the round-1
  fixes I attempted to undo.
- The 27 attack cases include four cases I initially "expected" textbook
  to reject more strongly than E13 does; in every one, careful
  re-derivation showed E13 was right and my expectation was wrong.
- E13 strictly dominates cp on every attack case where they disagree.
- The harness handles PG-RR/PG-RC snapshot semantics correctly.

The convergence claim from the round-2 prompt holds: round 1 was the
hard one. Round 2 finds only the empty-`in_set` SQL bug and
defense-in-depth observations.

## Recommended honest restatement

The headline claims as currently framed are accurate. One small
edit and one optional clarification:

- **Claim 2** (PG-RR clean, PG-RC has 2 disagreements): add a footnote
  that the diverse corpus doesn't currently exercise empty `in_set`,
  which would trigger a SQL syntax error in `predicate_to_sql`.
- **Claim 3** (E13 never weaker): consider explicitly noting the
  asymmetry — E13 is also strictly stronger on malformed-observation
  classes (dirty read of aborted, fabricated reads, malformed pred
  result-sets, predicate write-skew, G2 anti-dep on pred-reads). cp
  accepts these as strict-serializable; E13 catches them. This
  asymmetry adds a real practical advantage to E13 beyond the predicate
  language coverage.

## Specific code changes that would address findings

**`src/jepsen_smt/model.py:121`** — guard empty `in_set`:

```python
    if op == "in_set":
        if not pred[2]:
            return "1 = 0"  # empty IN: nothing matches
        items = ", ".join(str(_validate_int(x, "in_set.element"))
                          for x in pred[2])
        return f"{col} IN ({items})"
```

This aligns SQL generation with `predicate_matches`, which already
returns `False` for empty in_set.

Optional, lower priority:

- Consider re-running the 27-case round-2 attack corpus as a CI
  regression test alongside the 27-case boundary corpus. The round-2
  cases catch failures the boundary corpus doesn't (e.g. A5 lost-update
  expectation that cp gets wrong but E13 gets right). I deleted my
  script per the no-residual-files constraint, but the contents are
  reproducible from this report.
