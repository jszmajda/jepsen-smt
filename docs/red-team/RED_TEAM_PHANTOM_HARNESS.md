# RED-TEAM: Phantom-Driving Harness (`run_postgres_scheduled`)

**Date:** 2026-04-23
**Reviewer:** hostile red-team (Claude Opus 4.7, 1M ctx)
**Target:** `src/jepsen_smt/harness.py::run_postgres_scheduled` and the
team's two end-to-end claims (PG REPEATABLE READ + canonical-phantom
schedule -> empty/empty; PG READ COMMITTED + same -> empty/[(1,100)]).
**Database:** `jepsen_smt_redteam` (Postgres 16.13, Homebrew, localhost).

---

## Verdict per claim

| # | Claim | Verdict |
|---|---|---|
| 1 | The schedule-driven driver correctly orders commits and ops as specified | **WEAKENS_CONCLUSION** |
| 2 | PG REPEATABLE READ correctly fixes T0's snapshot (no phantom) under the canonical schedule | **SUPPORTS_CONCLUSION** |
| 3 | PG READ COMMITTED correctly produces phantom under the same schedule | **SUPPORTS_CONCLUSION** |
| 4 | INSERT and DELETE work end-to-end against real PG | **SUPPORTS_CONCLUSION** |
| 5 | The driver doesn't introduce false-positive phantoms | **WEAKENS_CONCLUSION** (concrete reproduction) |

The two empirical end-to-end claims (2, 3, 4) hold up under heavy
testing: 100/100 stable RR runs, 100/100 stable RC runs, 0/50 spurious
RR phantoms, manual psql reproduction byte-identical to the harness,
own-write semantics for DELETE/INSERT correct, INSERT/DELETE/INSERT
sequence correct, rollback cleanly discards. So the *witnessed*
phantom-vs-no-phantom split is real and reproducible.

What WEAKENS the broader correctness story is the harness's
**permissive treatment of malformed schedules** (claim 1) and one
concrete false-positive path (claim 5):

> A schedule with even a single stray "op" event after a "commit"
> event for the same tid silently overwrites earlier observations and
> can promote a legal-SI run to a phantom-read verdict.

This is not a bug in the SUT or the oracle — the SUT and oracle
behave correctly. It's a contract-enforcement gap in the driver. A
schedule producer that emits an extra event accidentally turns a
green run red, and there is no warning.

---

## Concrete findings

### F1 — Op-after-commit corrupts earlier observations (claim 5)

`run_postgres_scheduled` does not invalidate a connection after
`commit`. Subsequent `("op", tid, …)` events still find `tid in conns`
(since the dict is only popped in `finally`) and execute against a
fresh implicit transaction on that connection. The result of that
implicit-tx read is then written into `obs.reads` /
`obs.predicate_reads` *under the same key as the original observation*,
silently replacing it.

Reproduction (see `/tmp/PHHRN_attacks2.py` attack k):

Schedule (RR isolation):
```
begin 0; begin 1;
op 0 0;        # legitimate read in tx 0 -> []
op 1 0;        # T1 inserts (1,100)
commit 1;
op 0 1;        # legitimate read in tx 0 -> [] (snapshot fixed by RR)
commit 0;
op 0 0;        # SCHEDULE BUG: re-dispatches op 0 of tx 0
```

Harness output:
- `obs.predicate_reads[(0, 0)] = [(1, 100)]` (overwritten by post-commit autocommit read)
- `obs.predicate_reads[(0, 1)] = []`
- Oracle verdict: **phantom-read**

The actual transactional run was correct (RR fixed the snapshot, both
reads got `[]`); but the harness reports a phantom because the
trailing op leaked an unrelated read through the same observation
key. **A buggy schedule turns a clean run red.**

Suggested defenses:
- After `commit`/`rollback`, pop `tid` from `conns` and close the
  connection, so further `op` events for that tid hit the
  `if tid not in conns: continue` guard.
- Refuse to overwrite an existing key in `obs.reads`/`obs.predicate_reads`
  (assert it's empty, or log).
- Validate the schedule shape before execution.

Severity: **high** for the harness as a future test driver. Low for
the *specific* canonical-phantom run the team executed today, because
that schedule was hand-written and contains no stray events.

### F2 — Out-of-range `op_idx` raises uncaught IndexError (attack e)

```python
op = skeleton.transactions[tid].ops[op_idx]
_execute_op_pg_extended(...)
```

The IndexError on `ops[op_idx]` is evaluated *before* the cursor's
`try/except` is reached, so it propagates out of the function. The
`finally:` clause does close connections, so we don't leak handles,
but the caller gets a bare exception rather than a typed verdict /
recorded abort. Cf. attacks (e1) where `op_idx=99` raised
`IndexError: list index out of range`.

Severity: **medium**. Defensive: validate the schedule against the
skeleton before executing.

### F3 — Silent acceptance of pre-begin and post-rollback events (attack a, m)

The harness silently no-ops these inputs:
- `("op", tid, …)` before `("begin", tid)` — *no* observation, no error.
- `("commit", tid)` before `("begin", tid)` — `if tid not in conns: continue`.
- Duplicate `("begin", tid)` — second begin overwrites `conns[tid]`,
  the first connection is still tracked and closed in `finally:` only
  because Python's GC keeps one ref via the previous binding (in fact
  it isn't kept; see F4 below).
- `("op", tid, …)` after `("rollback", tid)` — guarded by `obs.aborted.get(tid)`. ✓ correct.
- Double `("commit", tid)` — second commit silently no-ops (psycopg's
  `commit()` on a clean connection is a no-op).

These are all **silent**: no exceptions, no `obs.error` populated. A
mis-shaped schedule passes through without complaint and the verdict
is whatever the surviving partial sequence happens to produce.

Severity: **medium**. Schedule contracts are easy to violate
inadvertently (op/commit ordering bugs in a generator, duplicated
events from a fuzzer); a safer driver would either raise or annotate
`obs.error`.

### F4 — Double-begin: connection-leak risk (attack l)

When the schedule contains `("begin", 0)` twice, `conns[0]` is
overwritten on the second begin. The first connection's reference is
dropped immediately (no other strong reference). In CPython, the
psycopg connection is finalized via __del__, which (per psycopg docs)
closes the connection — but this is non-deterministic and not
guaranteed across Python implementations.

Empirical check: 1 in-flight conn before the test, 1 after — no
durable leak in CPython on this run. So the *practical* risk is low
for short test runs; for long-running campaigns or PyPy it could be
real.

Severity: **low** (in CPython, today). The bigger issue is the silent
acceptance per F3.

### F5 — Connection use-after-rollback (attack m): correctly handled

Op-events on a tid whose `aborted` flag is True are correctly skipped
(line 231: `if obs.aborted.get(tid) or tid not in conns: continue`).
This matches the harness's behavior on the SQLite path. ✓ no defect.

### F6 — Auto-populate logic is correct under partial INSERT (attack p)

When the skeleton inserts only `k=1` and `n_keys=3`, the harness
auto-populates keys `0, 2` with `v=0` and lets the INSERT add `k=1`.
Predicate `("all",)` returns `[(0,0), (1,50), (2,0)]`; final state
`{0:0, 1:50, 2:0}`. ✓ correct.

### F7 — DELETE / INSERT / mixed semantics correct (attacks h, i)

- `insert(0,5); pr(all); delete(0); pr(all)` -> `[(0,5)]` then `[]`,
  final `{}`. ✓
- `insert(0,100); delete(0); insert(0,200); pr(all)` -> `[(0,200)]`,
  final `{0:200}`. ✓

### F8 — PK conflict on concurrent INSERT (attack g)

Both `insert(0,100)` and `insert(0,200)` queued, both connections
under RR. T0 inserts first; T1 blocks on the row lock; the per-conn
`statement_timeout=2000` fires; T1 aborts cleanly. Final `{0:100}`,
`obs.aborted={0:False, 1:True}`, `obs.error` records the timeout. ✓

### F9 — Stability and reproducibility (attacks b, c, j)

| Test | Result |
|---|---|
| 100× RR + canonical phantom schedule | 100/100 `(legal-si, [], [])` |
| 100× RC + canonical phantom schedule | 100/100 `(phantom-read, [], [(1,100)])` |
| 50× RR-spurious-phantom check | 0 spurious phantoms |
| Manual psql translation of RC run | byte-identical to harness output |

No flakiness, no race-induced false positives observed under
localhost Postgres on a quiet machine. (Caveat: under heavy CPU
contention or network jitter the absolute timings could differ — but
the schedule is logically deterministic, so it shouldn't matter.)

### F10 — Late-T0 / late-commit variants (attacks r, s)

- T1 commits *before* T0 begins under RR: T0 sees the insert in both
  reads (`[(1,100)], [(1,100)]`); legal-si. ✓
- T1 begins early but commits *after* T0 commits under RC: T0 sees
  `[]` in both reads (T1's insert never visible); legal-si. ✓

These confirm that the schedule's commit ordering really does drive
the observed values, i.e., the harness isn't just reporting some
canned answer.

### F11 — `n_keys=0` edge case (attack t)

Skeleton with `n_keys=0` and a single `pr(("all",))`: empty result,
empty final state, no errors. ✓

### F12 — RC non-phantom workload (attack d)

T0/T1 both do read-only predicate scans, no writes anywhere. RC, no
phantom, no anomaly. ✓ No false positives.

### F13 — Rollback discards writes (attack f)

T1 inserts (1,100) then rolls back. T0 reads twice across the
rollback under RC: `[], []`. Final state `{0:0}`. ✓

---

## Mutation-test cross-check

To verify the end-to-end test would *catch* an introduced bug, I
mutated `harness.py` in three ways, ran the baseline test, observed
the breakage, then restored.

| Mutation | Baseline outcome | Detected? |
|---|---|---|
| Replace `commit()` with `rollback()` in commit branch | RC arm: read#2 becomes `[]`, no phantom emitted | YES |
| Skip `c.isolation_level = iso_enum` | RR arm now produces phantom (Postgres default is RC) | YES |
| Stub INSERT to `pass` | Both arms: read#2=`[]`, no phantom anywhere | YES |

All three mutations were detected by the canonical phantom
schedule, restoring confidence that the test-pair (RR + RC, same
schedule, divergent verdicts) is a *discriminating* end-to-end check.
The test isn't a tautology.

`diff` of harness vs. backup confirms full restoration after testing.

---

## Independent-reproducibility check (claim independence)

Manual hand-translation of the RC canonical phantom schedule, run via
plain `psycopg` calls (no harness):

```python
# T0 conn: SELECT k, v FROM kv WHERE v = 100 ORDER BY k  -> []
# T1 conn: INSERT INTO kv (k,v) VALUES (1,100); COMMIT
# T0 conn: SELECT k, v FROM kv WHERE v = 100 ORDER BY k  -> [(1,100)]
# T0 conn: COMMIT
```

Manual output: `pre=[] post=[(1,100)]`.
Harness output: `pre=[] post=[(1,100)]`.

Bit-identical. ✓ The harness is faithfully reflecting Postgres'
behavior, not synthesizing a verdict.

---

## Summary

The team's two end-to-end claims (the canonical phantom under RR
vs. RC) are real and reproducible: 100/100 stability, mutation tests
detect injected bugs, manual translation matches. The encoding
itself (predicate-read SQL generation, INSERT/DELETE handling,
isolation-level wiring, commit-ordering semantics) is correct on every
case I tried.

The harness has a measurable correctness gap, however, in
**schedule-contract enforcement**: malformed schedules (op-before-begin,
op-after-commit, double-begin, double-commit, out-of-range op_idx)
are silently no-op'd, raise un-typed exceptions, or — most damaging —
silently *overwrite* earlier observations and produce a false phantom
verdict (F1 / attack k).

For the today's hand-written schedules, this risk is hypothetical:
the schedules are short and visibly correct. For *generated*
schedules (fuzzers, SMT solvers, replay traces), it's a concrete
hazard. I would weight the team's claim 5 ("the driver doesn't
introduce false-positive phantoms") to **WEAKENS_CONCLUSION**, not
overturn — they get the right answer on intentional inputs, but a
buggy or adversarial schedule generator can extract a false phantom
from the same harness.

### Recommended hardening (for future work, not asked for)

1. After `commit` or `rollback`, pop `tid` from `conns` (and close
   the connection) so subsequent `op` events for that tid silently
   no-op via the existing `tid not in conns` guard.
2. Validate schedules: every `op` is preceded by a matching `begin`
   for the same tid; `op_idx` is in range; no event after
   `commit`/`rollback` for that tid.
3. Don't overwrite `obs.reads` / `obs.predicate_reads` for an
   already-recorded key — assert or append to an `obs.error` field.
4. Tighten the `_execute_op_pg_extended` wrapper to also catch
   IndexError / KeyError raised before cursor open.

---

## Test-evidence files

- Baseline reproducer: `/tmp/PHHRN_baseline.py`
- Attack suite a–j: `/tmp/PHHRN_attacks.py`
- Attack suite k–t: `/tmp/PHHRN_attacks2.py`
- Backup of harness pre-mutation: `/tmp/PHHRN_redteam_harness.py.bak`
- Restoration verified by `diff` (zero bytes different).

Database left with `kv` table (post-test residue from final attack);
no schema-level damage. Run any subsequent test that resets `kv` and
all is well.
