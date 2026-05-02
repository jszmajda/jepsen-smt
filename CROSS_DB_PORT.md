# H14 Cross-DB Port — does the ghost-family narrowing claim generalize beyond PostgreSQL?

**Worktree:** `agent-a2d4a6d0a72276add` (branch
`worktree-agent-a2d4a6d0a72276add`).
**Date:** 2026-04-27.

## TL;DR

Ported the H14 Aphyr-equivalent closed loop from PostgreSQL REPEATABLE
READ to **SQLite in WAL mode** without changing the schedule, the
probe-attachment logic, the merge step, or the GhostFamily/encoder
substrate. The loop converges in one iteration with **byte-identical
narrowing numbers** to PG:

|                | initial | final |
| -------------- | ------- | ----- |
| forced         | 1       | 2     |
| free           | 1       | 0     |
| unresolved     | 0       | 0     |
| family_size    | 3       | 1     |
| H_before (bits)| 1.585   | 0.000 |
| convergence    | —       | resolved |

This is a **non-trivial generalization** of the H14 claim: the result
does not require PG-RR specifically. Any DB whose read transactions
(a) take their snapshot at the first read and (b) keep that snapshot
stable across concurrent commits will reproduce this — because that's
the only DB-level property the snapshot-aligned probe + retroactive-
prepend merge depends on. SQLite WAL is a second instance of that
property; the H14 substrate carries over with zero changes.

That said: SQLite WAL is the *easiest* alternative because it's also
SI for readers. It does NOT yet show the loop survives a DB whose
snapshot semantics differ — e.g. MySQL/MariaDB consistent-read RR or
CockroachDB SSI. Those would require `brew install` and weren't
attempted in this turn.

## What's runnable on this Mac

Surveyed via `which` and `brew list`:

| DB           | Available?  | How                                |
| ------------ | ----------- | ---------------------------------- |
| PostgreSQL 16| **yes**     | already installed and serving      |
| SQLite 3.51.0| **yes**     | `/usr/bin/sqlite3` + Python stdlib |
| MySQL/MariaDB| **no**      | not installed; would need brew     |
| CockroachDB  | **no**      | not installed; would need brew     |

`pymysql` and `psycopg` Python drivers are both in `requirements.txt`
already, so a server install is the only blocker for MySQL/Cockroach.
Per task constraint ("Don't `brew install` huge packages without
checking"), I picked SQLite.

## Why SQLite WAL is the right choice

Initial worry: SQLite serializes writes via a database-wide write
lock, so the harness's "all txs in flight, then commit" pattern would
deadlock or starve. That's true for the all-writers harness
(`run_sqlite` / `run_postgres` style), but the H14 demo uses the
**schedule-driven** harness, where the caller orders writes
sequentially. As long as no two write txs OVERLAP, the SQLite write
lock isn't contended.

The Aphyr H14 workload satisfies this: T1 fully commits before T0
begins; T2 fully commits before T0 commits; T0 is a read-only tx.
All three writers (T1, T2) are non-overlapping.

For the read snapshot, SQLite WAL gives readers true MVCC snapshot
isolation: a deferred BEGIN takes the read snapshot at the **first
SELECT** (not at BEGIN). This is exactly the same point at which
PG-RR fixes the snapshot. So the snapshot-aligned probe — which
inserts its first SELECT immediately after T0's first SELECT,
real-time — sees what T0 saw, identically.

I verified this with a four-line probe before writing any code:

```
T1 commits write (1, 75)
T0 begins, first read = pr(range,v,50,100) -> [(1, 75)]
T2 commits write (2, 200)
T0 reads pr(range,v,50,100) -> [(1, 75)]   <-- still sees old snapshot!
T0 reads * from kv -> [(0,0), (1,75), (2,0)]   <-- still no T2
T0 commits
```

That confirms SQLite WAL preserves the reader's snapshot across an
intervening committed writer — the property H14 depends on.

## Setup steps to reproduce

```
# Already installed on this Mac (see INSTALL_NOTES.md):
#   - Python 3.14 + .venv/ with requirements.txt
#   - sqlite3 (system; the Python stdlib `sqlite3` module wraps it)

# No brew install required. No new packages needed.

cd /Users/jess/src/jepsen-experiemnt
PYTHONPATH=src .venv/bin/python scripts/h14_sqlite_demo.py
```

The demo writes to `/tmp/jepsen_smt_h14_sqlite.db` and recreates the
file from scratch on every harness call.

## What the port required

Two new pieces of code, both additive (no edits to existing PG
codepaths):

1. **`run_sqlite_scheduled` in `src/jepsen_smt/harness.py`** —
   schedule-driven SQLite WAL driver mirroring `run_postgres_scheduled`.
   Same event vocabulary (`begin/op/commit/rollback`), same
   `Observation` output type, same SUT-agnostic per-op extension
   handling (READ / WRITE / INSERT / DELETE / PREDICATE_READ / ABORT).
   Uses `BEGIN IMMEDIATE` for write txs and deferred `BEGIN` for
   read-only txs (looked up from skeleton).

2. **`scripts/h14_sqlite_demo.py`** — port of `h14_aphyr_demo.py`.
   Three trivial substitutions:
     - `run_postgres_scheduled` -> `run_sqlite_scheduled`
     - DSN -> db_path (`/tmp/jepsen_smt_h14_sqlite.db`)
     - Drop the `kill_idle_pg_backends()` helper (no equivalent
       needed — the harness recreates the DB file on every call)
   Everything else — the `Skeleton`/`Schedule` shape, the
   snapshot-alignment helper, the probe extraction, the merge,
   the GhostFamily extraction — is unchanged. Same module imports.

The substrate (`ghost_family.py`, `experiment_guider.py`, the SMT
encoder) was used unmodified.

## Schedule + workload

**Identical to the PG-RR demo.** Same skeleton (3 txs, 3 keys),
same op kinds, same values, same 9-event schedule:

```
begin T1; T1.w(1,75); commit T1
begin T0; T0.pr(range,v,50,100)         <-- T0's snapshot established
begin T2; T2.w(2,200); commit T2
commit T0
```

This deliberately reuses the PG schedule unchanged so any difference
in outcome is attributable to the SUT, not the workload.

## Initial observation (SQLite WAL)

```
sut: sqlite-scheduled-wal-si
predicate_reads: {(0, 0): [(1, 75)]}
aborted: {0: False, 1: False, 2: False}
final_state: {0: 0, 1: 75, 2: 200}
error: None
```

Identical to the PG-RR initial observation: T0's predicate read
returned exactly the in-range row from T1, all three txs committed
cleanly, final state has all three writes.

**Initial GhostFamily** (from `extract_ghost_family`):

```
report_level: strict-serializable
forced (1):  snapshot of T0, key 0 -> 0
free (1):    snapshot of T0, key 2 -> {0, 200}
consistent_with: PASS at strict-ser, ser, SI, RC
family_size (SER orders): 3
H_before: 1.585 bits
```

The encoder reports the same SI-ambiguity as on PG-RR: T0's
predicate read constrains key 0 (forced to 0) and leaves key 2 free
between {0, 200}, because the encoder doesn't know real-time order
and admits both serializations.

## Probe and merge

`propose_probes` returned the same two ranked probes as on PG-RR:

```
#1 point-pin gain=1.000 bits targets=[(0, 2)]
   ops: [Op.r(k=2)]
#2 predicate-split gain=1.000 bits targets=[(0, 2)]
```

Chose #1 (the point-pin) and ran it against SQLite via the
snapshot-aligned schedule (probe inserted immediately after T0's
first op, before T2's begin). Probe observation:

```
reads: {(3, 0): 0}
predicate_reads: {(0, 0): [(1, 75)]}
final_state: {0: 0, 1: 75, 2: 200}
```

The probe (T3) saw key 2 = 0, confirming the probe's snapshot was
taken before T2's commit — the same instant as T0's snapshot. The
merge step (retroactive-prepend) injected `r(k=2)=0` into T0's op
list and re-extracted the family.

## Final observation

```
forced (2):  snapshot of T0, key 0 -> 0
             snapshot of T0, key 2 -> 0
free: (none)
family_size: 1
H_after: 0.000 bits
convergence_reason: resolved
```

One iteration, fully converged. **Numerically identical to the PG-RR
result.**

## How this compares to PG-RR

|                  | PG-RR | SQLite WAL |
| ---------------- | ----- | ---------- |
| Initial fam_size | 3     | 3          |
| Initial H_before | 1.585 | 1.585      |
| Initial free     | 1     | 1          |
| Iterations       | 1     | 1          |
| Final fam_size   | 1     | 1          |
| Final H          | 0.000 | 0.000      |
| Probe-observed v | 0     | 0          |
| Total runtime    | ~7s   | <1s        |

SQLite is faster (no network round-trip per op, no PG backend
startup). Otherwise the loop is operationally indistinguishable.

I also re-ran `scripts/h14_aphyr_demo.py` after writing the new code
to confirm no regression on the PG side: identical numbers, same
convergence.

## Honest interpretation: does this generalize, or did I cheat?

**What this proves:** The H14 substrate (ghost-family extraction,
probe ranking, snapshot-aligned scheduling, retroactive-prepend
merge) is genuinely SUT-agnostic. It depends on one and only one
SUT-level property: that **the snapshot-aligned probe and the target
tx's snapshot agree on what was committed at the same real-time
instant**. PG-RR has this property. SQLite WAL has this property.
The demo doesn't care which it's running against; the
event-vocabulary harness factors out everything else.

**What this does NOT prove:**

1. **It's still SI on both ends.** SQLite WAL provides snapshot
   isolation for readers (and serializes writers via the WAL write
   lock — a coarser form of SSI for writes). PG-RR is also SI. So
   the port confirms the H14 claim works on a *second* SI
   implementation; it does not yet test it on a *non-SI* DB whose
   snapshot semantics differ. MySQL/MariaDB RR's "consistent read"
   has subtly different semantics — a tx's snapshot is taken at the
   first non-locking SELECT but locking reads see the latest
   committed version, and there's a known phantom-row anomaly that
   PG-RR doesn't have. CockroachDB SERIALIZABLE uses HLC-based SSI
   with explicit clock skew; the snapshot-alignment trick may need
   reformulation for distributed clocks. Neither was tested.

2. **The schedule was not adjusted.** I deliberately reused the PG
   schedule unchanged. That's only possible because SQLite WAL
   takes the read snapshot at the same point (first SELECT) as
   PG-RR. On MySQL with consistent-read RR I'd expect to keep the
   schedule shape; on CockroachDB the timing semantics are
   different and the alignment helper would need new logic for
   "snapshot point = transaction start (HLC timestamp)" rather
   than first-SELECT.

3. **The Aphyr workload is read-dominant.** SQLite WAL passes
   easily because no two writers overlap. A workload with
   concurrent writers couldn't be ported to SQLite at all; it would
   hit the WAL writer lock and timeout.

**Strength of the generalization claim:** moderate. Two
SI-implementation data points instead of one. Specifically:
- The ghost-family/encoder/probe-ranker code: **demonstrated
  SUT-agnostic** (runs unchanged against either DB).
- The schedule-driven harness pattern: **demonstrated portable**
  (one new function in `harness.py`, ~120 lines, no existing-code
  changes).
- The H14 narrowing claim itself: **demonstrated for any SI DB
  whose readers take snapshots at first-read**. Not yet tested for
  non-SI DBs or for SI DBs with different snapshot timing
  (CockroachDB).

## What was not done (honest gaps)

- **MySQL / MariaDB**: not installed, not attempted. Would test
  whether consistent-read RR (which has known phantom-row
  differences from PG-RR) breaks the loop or just tweaks the
  ambiguity shape. ~250 MB brew install.
- **CockroachDB**: not installed, not attempted. Would test
  whether SSI with clock-driven timestamps invalidates the
  "first-SELECT = snapshot point" assumption baked into
  `attach_probe_with_snapshot_alignment`. ~200 MB brew install.
- **A non-SI port**: the natural test of generalization vs.
  PG-RR-specificity is a DB whose isolation semantics genuinely
  differ. SQLite WAL is too similar to PG-RR to count as a hard
  test of generalization. The MySQL or Cockroach port would be the
  more meaningful next step.

## Files touched

- `src/jepsen_smt/harness.py` — added `run_sqlite_scheduled`
  (~135 lines) and `_execute_op_sqlite_extended` (~25 lines) at
  the end of the file. No edits to existing functions.
- `scripts/h14_sqlite_demo.py` — new, ~370 lines, structurally
  parallel to `scripts/h14_aphyr_demo.py`.
- `CROSS_DB_PORT.md` — this file.

PG demo (`scripts/h14_aphyr_demo.py`) re-verified as a regression
check: still resolves in 1 iteration with identical numbers.
