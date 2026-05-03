# RED TEAM PREDICATE A — E13 predicate-read correctness

**Verdict: WEAKENS_CONCLUSION** (one critical bug; two minor permissiveness concerns; canonical phantom claim itself holds)

The "predicate support is correct end-to-end" framing is too strong. The
canonical phantom-read classification is correct, all seven predicate
kinds are wired up, predicate_matches and predicate_to_sql agree, and
the predicate-read constraints in check_si are confirmed load-bearing.
However, predicate reads do not implement read-your-own-writes — a
trivial single-tx legal history is misclassified as merely RC. This is
a clear correctness bug in E13's predicate handling, even if the
specific phantom example sidesteps it.

## Methodology

- Backed up `src/jepsen_smt/model.py` and `src/jepsen_smt/inference.py`
  to `/tmp/A_redteam_*.bak`. All mutations restored; verified by
  `diff` and `git diff --stat` returning empty at end.
- Constructed Observation objects directly (without driving real SUTs)
  for SI-OK and SI-violating cases over each predicate kind: all, eq,
  neq, gt, lt, range, in_set (over both 'k' and 'v' fields).
- Ran the canonical phantom-read fixture from
  `fixtures/textbook_anomalies.py`.
- Compared 16 distinct predicates against actual SQLite-evaluated
  WHERE clauses on 50 random rows, checking
  `predicate_matches` and `predicate_to_sql` agreement.
- Tested degenerate predicates (always-true, always-false,
  empty-in_set, range with lo>hi, very large positive/negative
  bounds), aborted-reader, aborted-writer-via-predicate, mixed
  point+predicate reads in same tx, two different predicates with
  different result sets, three-key phantom, symmetric phantom
  (delete-style), and unsorted/duplicate-key observations.
- For mutation (g) — load-bearingness — wrapped the predicate-read
  block in `check_si` in `if False:` and reran the canonical
  phantom-read.
- For mutation (h) — predicate semantics agreement — inverted the
  `neq` branch of `predicate_matches` and reran the phantom.
- Drove a real SQLite SUT for two single-tx histories that exercise
  read-your-own-writes through a predicate read.

## Mutations / Probes

### (a) All predicate kinds — single-read SI-OK case

For each kind, T1 commits (0, X) before T0 starts and T0 does a single
predicate read whose result set is consistent with T1's write on key 0
and the initial value 0 on key 1 (whether or not the predicate matches
0). E13 returns SI=True for: all, eq-v, neq-v0, gt-v, range-v,
in_set-v, eq-k. (`lt-v 50` originally appeared as SI=False; this was
an authoring error in the test — the predicate `v < 50` matches v=0,
so an observation that omits key 1 *is* SI-violating.)

### (a) All predicate kinds — phantom SI-violating case

T0 does the predicate read twice with results changing across the
reads (T1 commits a relevant write between). For all seven kinds E13
returns `{strict-ser: F, ser: F, si: F, rc: T}` — exactly the
phantom-read classification. **Holds.**

### (b) Always-true / always-false predicates

- `('all',)` with no writers, observed `[(0,0),(1,0)]`: all isolation
  levels pass.
- `('lt','v',-999)` (never matches non-negative values), observed `[]`:
  all isolation levels pass.
- Edge: `('range','v',100,50)` (lo > hi) and `('in_set','v',())`
  both produce always-false; both correctly accepted with `[]`.

### (c) Symmetric phantom

T2 sets (0, 100), T1 writes (0, 0) (delete-equivalent), T0 reads
predicate `neq, v, 0` first observing `[(0,100)]` then `[]`. E13
returns `{strict-ser: F, ser: F, si: F, rc: T}` — correct
RC-only classification.

### (d) Mixed point + predicate read in same tx

- T0 = `r(0)`, `pr(eq,'k',0)` with consistent observations
  (`r(0)=100` and `pr=[(0,100)]`) → all isolation levels accept.
- Same tx with inconsistent observations (`r(0)=100`, `pr=[(0,200)]`)
  → all isolation levels reject (correct).

### (e) Different predicates, different sets in same tx

T0 = `pr(neq,v,0)` returning `[(0,100),(1,50)]`, then `pr(lt,v,100)`
returning `[(1,50)]`. Different predicates, legitimately different
sets. E13 accepts at all isolation levels (correct: this is not a
phantom).

### (f) Empty predicate result on populated DB

T1 writes (0, 100) and (1, 200); T0 reads `pr(lt,v,-1)`, observes
`[]` — no row could possibly match. All isolation levels accept
(correct).

### (g) Load-bearingness of predicate-read constraints in check_si

Mutated `inference.py::check_si` to wrap the predicate-read constraint
block in `if False:`. Re-ran the canonical phantom fixture:

| | strict-ser | ser | si | rc |
| --- | --- | --- | --- | --- |
| baseline | F | F | F | T |
| mutated | F | F | **T** | T |

The mutated SI passes (incorrect) — confirms the predicate-read
constraints in check_si are load-bearing. SER and strict-SER are not
affected by this mutation because they have their own predicate-read
constraint blocks (lines 380–436 and 514–568). Restored.

### (h) predicate_matches vs predicate_to_sql agreement

Generated 50 random (k, v) rows with k in [-200, 200], v in [-1000,
1000], and tested 16 predicates spanning all kinds (including extreme
values like `eq, v, -2^31`, `gt, v, 2^40`, `lt, v, -2^40`). Inserted
into in-memory SQLite, ran the SQL WHERE clause, and compared the
returned set with the Python `predicate_matches` predicate set.

**All 16 predicates produced identical row sets in SQL and Python.**
The two functions agree on the 50-row sample.

Mutation: inverted `neq` to `==` in `predicate_matches`. Re-ran the
phantom fixture; classification flipped to `{ssr: F, ser: F, si: F,
rc: F}` — strongest=None. Confirms the encoder is sensitive to
predicate_matches and a divergence between it and predicate_to_sql
would cascade through every E13 check. Restored.

### (i) Out-of-range predicate values

Tested `gt 2^62`, `lt -2^62`, `range -2^60..2^60`, `eq, v, -1`. All
produced internally consistent classifications (always-true range
case correctly accepts the full result; always-false cases accept
empty result). No off-by-one / sign / overflow issues observed.

### (extra) Predicate read after own write — REAL SUT, REAL BUG

Constructed minimal single-tx skeleton:

```
T0: w(0, 100), pr(neq, v, 0)
```

Drove against actual SQLite (serializable). The harness produces
`predicate_reads[(0, 1)] = [(0, 100)]` — the tx observes its own
write, which is mandatory under every isolation level (read-your-own-
writes).

E13 classifies this as:

```
{strict-serializable: False, serializable: False,
 snapshot-isolation: False, read-committed: True}
```

with note "predicate_read in tx 0 op 1: key 0 observed value 100 but
no committed writer of that value". Repeated with `pr → w → pr`
single-tx skeleton: same outcome.

**Root cause.** `inference.py::check_si` (lines 184–251),
`check_ser` (lines 382–436), and `check_strict_ser` (lines 515–568)
all consult `_writers_of_key(sk, obs, k, exclude_tid=tid)` which
deliberately excludes the reader's own writes. Unlike the point-read
constraint block (lines 256–271, 350–355, 478–484) which calls
`_own_preceding_write` and short-circuits when the value matches a
preceding self-write, the predicate-read constraint block has no
analogous short-circuit. A predicate read that legitimately observes a
self-write is therefore rejected at SI/SER/strict-SER, leaving only
RC (which also rejects when the only writer of (k, v) is the reader
itself — see lines 129–134).

In this single-tx scenario RC happens to accept because key 0 is in
the result set with v=100 and SQLite's actual final state shows
(0,100); but the "no committed writer" check in RC (line 130) does
*not* exclude the reader's own tid, so it should reject too. Reading
the code, `_writers_of_key_value` (lines 43–52) iterates *all* txs
including the reader, so the reader's own tx is treated as a
"committed writer" of (k, v) under RC if it isn't aborted — which is
why RC permits the case. This means RC accidentally tolerates the
own-write predicate read, but SI/SER/strict-SER strictly reject it.

The conclusion's textbook phantom case dodges this bug because both
T0 reads have no preceding self-write of any matched key (T0 is
read-only). But any history with a tx that writes-then-predicate-reads
its own key — or any harness that emits one — is misclassified.

### (extra) Predicate read with single read returning empty when initial 0 matches — RC permissiveness

Skeleton: T0 alone, `pr(eq, v, 0)`, observed `[]`. Both keys have
initial value 0, which matches the predicate. SI/SER/strict-SER
correctly reject ("every reachable value matches the predicate").
**RC accepts.** This is consistent with the codebase's reading of
RC-permits-phantom (a single empty result is treated as a degenerate
zero-row read) but is debatable: an empty result that omits committed
rows is plausibly an RC violation, since RC requires reads to see
some committed value. Borderline interpretation issue, not a clear
bug; flagging for the team.

### (extra) Aborted-read via predicate (G1a)

T0: `pr(neq,v,0)` observing `[(0,100)]`; T1: `w(0,100), abort`; T2:
none. All four isolation levels (incl. RC) reject — correct. The
predicate-read RC validator does check `_writers_of_key_value` which
filters out aborted txs.

## Bottom line

**Predicate support is mostly correct, but not "correct end-to-end."**

What holds:
- The canonical phantom-read fixture in `fixtures/textbook_anomalies.py`
  is correctly classified `strongest=read-committed`.
- All seven predicate kinds (all, eq, neq, gt, lt, range, in_set) are
  encoded consistently between `predicate_matches` (Python) and
  `predicate_to_sql` (SQL); the two functions agree on a 50-row
  random sample across 16 distinct predicates.
- Predicate-read constraints in `check_si` are load-bearing
  (mutation g): without them, the canonical phantom is misclassified
  as SI.
- Aborted-writer leakage is correctly rejected by all checks.
- Symmetric (delete-style) phantom, three-key phantom, mixed
  point+predicate inconsistency, and divergent-predicate same-tx
  reads are all classified correctly.
- Out-of-range numeric predicate values (±2^60+) handle without
  overflow or sign issues.

What does NOT hold:
- **Critical bug: predicate reads ignore read-your-own-writes.**
  A single-tx legal history `T0: w(0,100), pr(neq,v,0)` produces
  observation `predicate_reads[(0,1)] = [(0,100)]` from real SQLite,
  but E13 classifies this as merely RC, with SI/SER/strict-SER all
  rejecting because the reader's own write isn't visible to the
  predicate-read constraint block. The point-read constraint block
  *does* handle this via `_own_preceding_write`; the predicate-read
  block does not. This affects any history where a tx writes a key
  and later does a predicate read that includes that key.
- Minor: `check_rc`'s predicate-read validator does not flag empty
  results when the initial value 0 matches the predicate. Whether
  this is RC-permitted is debatable; in any case the SI/SER/strict-SER
  blocks do flag it.

The team should add an `_own_preceding_write` lookup inside the
predicate-read constraint blocks of `check_si`, `check_ser`, and
`check_strict_ser`: for each k in the predicate-read result, if the
reader's own tx has a preceding write of k, the observed value must
match that write (no constraint on other writers). For the "k not in
S" branch, similarly: if the reader's own preceding write of k
yields a value that doesn't match the predicate, k is correctly
absent regardless of other writers.

Files relevant to follow-up:
- `/Users/jess/src/jepsen-experiemnt/src/jepsen_smt/inference.py`
  — predicate-read blocks at lines 184–251 (SI), 382–436 (SER),
  515–568 (strict-SER); `_own_preceding_write` helper at lines 55–70.
- `/Users/jess/src/jepsen-experiemnt/src/jepsen_smt/inference.py`
  — `check_rc` predicate-read block at lines 114–134 needs to gate
  the "no committed writer" check on `_own_preceding_write` or
  exclude the reader's own tid in `_writers_of_key_value`.
- `/Users/jess/src/jepsen-experiemnt/src/jepsen_smt/model.py`
  — `predicate_matches` / `predicate_to_sql` checked against SQL,
  agree on tested predicates.
