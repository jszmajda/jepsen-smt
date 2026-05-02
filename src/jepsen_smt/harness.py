"""Execute a Skeleton against a SUT (SQLite or PostgreSQL).

The driver opens one connection per transaction, BEGINs them all, sends
each op in roughly schedule order with one round per op-index, then
COMMITs in commit-time order. This guarantees concurrency: every tx is
in flight before any commits.

Reads return the SUT's actual observed values; writes are sent as
parameterized SQL. The returned `Observation` records what each read saw
and which (if any) tx aborted.
"""

from __future__ import annotations

import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Optional

from .model import Op, OpKind, Skeleton, predicate_to_sql


# ---------- Observation type ----------

@dataclass
class Observation:
    """Outcome of running one Skeleton against a SUT.

    reads[(tid, op_idx)] = value read (None if the read failed / tx aborted)
    predicate_reads[(tid, op_idx)] = list of (k, v) rows matching the
        predicate at the moment of the read. Empty list means the
        predicate matched no rows.
    aborted[tid] = True if the tx was aborted by the SUT
    final_state[key] = value visible in the DB after all commits.
    start_ns[tid] / commit_ns[tid] = wall-clock times for strict-ser
        classification.
    """
    skeleton: Skeleton
    reads: dict[tuple[int, int], Optional[int]] = field(default_factory=dict)
    predicate_reads: dict[tuple[int, int], list[tuple[int, int]]] = (
        field(default_factory=dict))
    aborted: dict[int, bool] = field(default_factory=dict)
    final_state: dict[int, Optional[int]] = field(default_factory=dict)
    start_ns: dict[int, Optional[int]] = field(default_factory=dict)
    commit_ns: dict[int, Optional[int]] = field(default_factory=dict)
    sut: str = ""
    error: Optional[str] = None


# ---------- SQLite driver ----------

def _sqlite_setup(db_path: str, n_keys: int):
    conn = sqlite3.connect(db_path, isolation_level=None, timeout=5)
    conn.execute("DROP TABLE IF EXISTS kv")
    conn.execute("CREATE TABLE kv (k INT PRIMARY KEY, v INT)")
    for k in range(n_keys):
        conn.execute("INSERT INTO kv (k, v) VALUES (?, 0)", (k,))
    conn.close()


def run_sqlite(skeleton: Skeleton, db_path: str = ":memory:") -> Observation:
    """Run a skeleton against SQLite SERIALIZABLE.

    SQLite's default isolation under file:rw + WAL is effectively
    serializable; concurrent writers serialize on the database lock.
    For :memory: we use a shared cache so connections see each other.
    """
    obs = Observation(skeleton=skeleton, sut="sqlite-serializable")
    conns: list[sqlite3.Connection] = []
    if db_path == ":memory:":
        # Shared in-memory: every connection sees the same DB.
        # SQLite requires "file::memory:?cache=shared" with uri=True.
        db_path = "file::memory:?cache=shared"
        uri = True
    else:
        uri = False

    try:
        # Setup: one helper connection writes initial state.
        helper = sqlite3.connect(db_path, uri=uri, isolation_level=None, timeout=5)
        helper.execute("DROP TABLE IF EXISTS kv")
        helper.execute("CREATE TABLE kv (k INT PRIMARY KEY, v INT)")
        for k in range(skeleton.n_keys):
            helper.execute("INSERT INTO kv (k, v) VALUES (?, 0)", (k,))
        # Keep helper open so :memory: shared cache stays alive.

        for _ in skeleton.transactions:
            c = sqlite3.connect(db_path, uri=uri, isolation_level=None, timeout=5)
            # SQLite serializable-ish: BEGIN IMMEDIATE acquires write lock.
            conns.append(c)

        for tid, _ in enumerate(skeleton.transactions):
            obs.start_ns[tid] = time.perf_counter_ns()
            try:
                conns[tid].execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as e:
                obs.aborted[tid] = True
                obs.error = f"begin tx{tid}: {e}"
                obs.commit_ns[tid] = time.perf_counter_ns()
                continue
            obs.aborted[tid] = False

        # Op-index round-robin: round 0 of each tx, then round 1, etc.
        max_ops = max(len(t.ops) for t in skeleton.transactions)
        for round_idx in range(max_ops):
            for tid, txn in enumerate(skeleton.transactions):
                if round_idx >= len(txn.ops) or obs.aborted.get(tid):
                    continue
                op = txn.ops[round_idx]
                _execute_op(conns[tid], tid, round_idx, op, obs)

        # Commit phase
        for tid, txn in enumerate(skeleton.transactions):
            if obs.aborted.get(tid):
                try:
                    conns[tid].execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                obs.commit_ns.setdefault(tid, time.perf_counter_ns())
            else:
                # If skeleton has explicit ABORT, rollback; else commit.
                explicit_abort = any(o.kind == OpKind.ABORT for o in txn.ops)
                try:
                    if explicit_abort:
                        conns[tid].execute("ROLLBACK")
                        obs.aborted[tid] = True
                    else:
                        conns[tid].execute("COMMIT")
                    obs.commit_ns[tid] = time.perf_counter_ns()
                except sqlite3.OperationalError as e:
                    obs.aborted[tid] = True
                    obs.commit_ns[tid] = time.perf_counter_ns()
                    obs.error = (obs.error or "") + f" commit tx{tid}: {e};"

        # Final-state read: visible kv state after all commits.
        try:
            cur = helper.execute("SELECT k, v FROM kv")
            for row in cur.fetchall():
                obs.final_state[row[0]] = row[1]
        except sqlite3.Error as e:
            obs.error = (obs.error or "") + f" final-state read: {e};"
    finally:
        for c in conns:
            try:
                c.close()
            except Exception:  # noqa: BLE001
                pass
        try:
            helper.close()
        except Exception:  # noqa: BLE001
            pass

    return obs


# ---------- PostgreSQL driver ----------

_PG_ISOLATION_MAP = {
    "READ COMMITTED": "READ_COMMITTED",
    "REPEATABLE READ": "REPEATABLE_READ",
    "SERIALIZABLE": "SERIALIZABLE",
}


def run_postgres_scheduled(
    skeleton: Skeleton,
    schedule: list,
    dsn: str = "postgresql://localhost/jepsen_smt_redteam",
    isolation: str = "REPEATABLE READ",
) -> Observation:
    """Schedule-driven Postgres driver.

    `schedule` is a list of events, each one of:
      ("begin", tid)
      ("op", tid, op_idx)        — execute the op-th operation of tx tid
      ("commit", tid)
      ("rollback", tid)

    Unlike run_postgres (BEGIN-all-then-COMMIT-all), this lets the
    caller interleave commits between operations of other txs — which
    is what phantom-read tests need (T1 commits between T0's two
    predicate reads).

    Insert and delete ops are now executed against the SUT.
    """
    import psycopg
    from psycopg import IsolationLevel

    obs = Observation(skeleton=skeleton, sut=f"postgres-scheduled-{isolation.lower().replace(' ','-')}")
    iso_enum = getattr(IsolationLevel, _PG_ISOLATION_MAP[isolation])
    conns: dict[int, object] = {}
    helper = None
    for tid in range(skeleton.n_txns):
        obs.aborted[tid] = False

    try:
        helper = psycopg.connect(dsn, autocommit=True)
        with helper.cursor() as cur:
            cur.execute("DROP TABLE IF EXISTS kv")
            cur.execute("CREATE TABLE kv (k INT PRIMARY KEY, v INT)")
            # Initialize: only auto-populate keys that aren't being
            # explicitly inserted by some tx. For simplicity, populate
            # all 0..n_keys-1 unless there's an INSERT to that key
            # anywhere in the skeleton.
            inserted_keys = {
                op.key for txn in skeleton.transactions for op in txn.ops
                if op.kind == OpKind.INSERT
            }
            for k in range(skeleton.n_keys):
                if k in inserted_keys:
                    continue
                cur.execute("INSERT INTO kv (k, v) VALUES (%s, 0)", (k,))

        # Track which txs have completed (committed or rolled back) so
        # subsequent op events for them are rejected, not silently
        # re-executed (per RED_TEAM_PHANTOM_HARNESS finding F1: stray
        # op after commit re-executes against an autocommit connection
        # and overwrites prior obs.predicate_reads, fabricating
        # phantom verdicts).
        completed: set[int] = set()
        for ev_idx, event in enumerate(schedule):
            kind = event[0]
            tid = event[1]
            if kind == "begin":
                if tid in completed or tid in conns:
                    obs.error = (obs.error or "") + (
                        f" event #{ev_idx}: begin tx{tid} after "
                        f"{'completion' if tid in completed else 'prior begin'};")
                    continue
                if obs.aborted.get(tid):
                    continue
                c = psycopg.connect(dsn)
                c.autocommit = True
                with c.cursor() as cur:
                    cur.execute("SET statement_timeout = 2000")
                    cur.execute("SET lock_timeout = 2000")
                c.autocommit = False
                c.isolation_level = iso_enum
                conns[tid] = c
                obs.start_ns[tid] = time.perf_counter_ns()
            elif kind == "op":
                if tid in completed:
                    obs.error = (obs.error or "") + (
                        f" event #{ev_idx}: op on completed tx{tid};")
                    continue
                if obs.aborted.get(tid) or tid not in conns:
                    obs.error = (obs.error or "") + (
                        f" event #{ev_idx}: op on tx{tid} that "
                        f"{'is aborted' if obs.aborted.get(tid) else 'has no connection'};")
                    continue
                op_idx = event[2]
                if op_idx >= len(skeleton.transactions[tid].ops):
                    obs.error = (obs.error or "") + (
                        f" event #{ev_idx}: op_idx {op_idx} out of range "
                        f"for tx{tid};")
                    continue
                op = skeleton.transactions[tid].ops[op_idx]
                _execute_op_pg_extended(conns[tid], tid, op_idx, op, obs)
            elif kind == "commit":
                if tid in completed:
                    obs.error = (obs.error or "") + (
                        f" event #{ev_idx}: double commit tx{tid};")
                    continue
                if tid not in conns:
                    obs.error = (obs.error or "") + (
                        f" event #{ev_idx}: commit tx{tid} without begin;")
                    continue
                if obs.aborted.get(tid):
                    try: conns[tid].rollback()
                    except Exception: pass  # noqa: BLE001
                    obs.commit_ns[tid] = time.perf_counter_ns()
                    completed.add(tid)
                    continue
                try:
                    conns[tid].commit()
                    obs.commit_ns[tid] = time.perf_counter_ns()
                except Exception as e:  # noqa: BLE001
                    obs.aborted[tid] = True
                    obs.commit_ns[tid] = time.perf_counter_ns()
                    obs.error = (obs.error or "") + f" commit tx{tid}: {e};"
                completed.add(tid)
            elif kind == "rollback":
                if tid in completed:
                    obs.error = (obs.error or "") + (
                        f" event #{ev_idx}: double rollback tx{tid};")
                    continue
                if tid not in conns:
                    obs.error = (obs.error or "") + (
                        f" event #{ev_idx}: rollback tx{tid} without begin;")
                    continue
                try:
                    conns[tid].rollback()
                except Exception:  # noqa: BLE001
                    pass
                obs.aborted[tid] = True
                obs.commit_ns[tid] = time.perf_counter_ns()
                completed.add(tid)
            else:
                obs.error = (obs.error or "") + (
                    f" event #{ev_idx}: unknown event kind {kind!r};")

        # Final-state read.
        try:
            with helper.cursor() as cur:
                cur.execute("SELECT k, v FROM kv")
                for row in cur.fetchall():
                    obs.final_state[row[0]] = row[1]
        except Exception as e:  # noqa: BLE001
            obs.error = (obs.error or "") + f" final-state read: {e};"
    finally:
        for c in conns.values():
            try:
                c.close()
            except Exception:  # noqa: BLE001
                pass
        if helper is not None:
            try:
                helper.close()
            except Exception:  # noqa: BLE001
                pass
    return obs


def _execute_op_pg_extended(conn, tid: int, op_idx: int, op: Op, obs: Observation) -> None:
    """Like _execute_op_pg, plus INSERT and DELETE handling."""
    try:
        with conn.cursor() as cur:
            if op.kind == OpKind.READ:
                cur.execute("SELECT v FROM kv WHERE k = %s", (op.key,))
                row = cur.fetchone()
                obs.reads[(tid, op_idx)] = row[0] if row else None
            elif op.kind == OpKind.WRITE:
                cur.execute("UPDATE kv SET v = %s WHERE k = %s", (op.value, op.key))
            elif op.kind == OpKind.INSERT:
                cur.execute("INSERT INTO kv (k, v) VALUES (%s, %s)",
                            (op.key, op.value))
            elif op.kind == OpKind.DELETE:
                cur.execute("DELETE FROM kv WHERE k = %s", (op.key,))
            elif op.kind == OpKind.PREDICATE_READ:
                from .model import predicate_to_sql
                where = predicate_to_sql(op.predicate)
                cur.execute(f"SELECT k, v FROM kv WHERE {where} ORDER BY k")
                obs.predicate_reads[(tid, op_idx)] = [tuple(r) for r in cur.fetchall()]
            elif op.kind == OpKind.ABORT:
                pass
    except Exception as e:  # noqa: BLE001
        obs.aborted[tid] = True
        obs.error = (obs.error or "") + f" tx{tid} op{op_idx}: {e};"


# ---------- SQLite (WAL) schedule-driven driver ----------
#
# SQLite in WAL mode provides snapshot isolation for read transactions:
# a deferred BEGIN takes its read snapshot at the FIRST SELECT, and that
# snapshot is preserved for the lifetime of the transaction even as
# concurrent writers commit new versions to the WAL. This mirrors PG-RR
# semantics closely enough that the H14 snapshot-aligned probe should
# observe the same value the target tx's snapshot saw.
#
# Caveat vs. PG: SQLite allows AT MOST ONE concurrent writer (the WAL
# write lock). Workloads where two write transactions overlap cannot be
# scheduled. The H14 Aphyr workload has T1 fully commit before T0 begins
# and T2 fully commit before T0 commits, so writers never overlap; this
# fits within SQLite's constraints. Schedules where two writers OVERLAP
# will hit a "database is locked" timeout — by design, not a bug.


def run_sqlite_scheduled(
    skeleton: Skeleton,
    schedule: list,
    db_path: str = "/tmp/jepsen_smt_h14_sqlite.db",
    isolation: str = "WAL-SI",
) -> Observation:
    """Schedule-driven SQLite WAL driver — analogue of run_postgres_scheduled.

    Same event vocabulary: ("begin", tid), ("op", tid, op_idx),
    ("commit", tid), ("rollback", tid).

    Returns an `Observation` with `sut="sqlite-scheduled-wal-si"`.

    Implementation notes
    --------------------
    - The DB file is recreated on every call (DROP + CREATE), so each run
      starts from a clean state. Initial state: keys 0..n_keys-1 with v=0,
      excluding any key that is INSERTed somewhere in the skeleton.
    - WAL mode is enabled on the helper connection.
    - Per-tx connections use `isolation_level=None` (we manage txs with
      explicit BEGIN/COMMIT). Read-only txs use `BEGIN` (deferred), which
      establishes the read snapshot at the first SELECT — matching PG-RR.
    - Write txs use `BEGIN IMMEDIATE`, which acquires the WAL writer
      lock immediately. If another writer holds the lock, this raises
      OperationalError with "database is locked"; the tx is marked
      aborted. In the Aphyr workload writers never overlap, so this
      doesn't fire.
    - We do not know in advance whether a tx will write, so we look at
      the skeleton's tx body: if any op is WRITE/INSERT/DELETE, we use
      BEGIN IMMEDIATE; otherwise BEGIN (deferred).
    - `statement_timeout`/`lock_timeout` on PG → `timeout=N` on the
      sqlite3.connect (5s here).
    """
    obs = Observation(skeleton=skeleton,
                      sut=f"sqlite-scheduled-{isolation.lower().replace(' ','-')}")
    conns: dict[int, sqlite3.Connection] = {}
    helper: Optional[sqlite3.Connection] = None
    for tid in range(skeleton.n_txns):
        obs.aborted[tid] = False

    # Determine per-tx write-ness from the skeleton.
    def _tx_is_writer(tid: int) -> bool:
        return any(o.kind in (OpKind.WRITE, OpKind.INSERT, OpKind.DELETE)
                   for o in skeleton.transactions[tid].ops)

    try:
        # Recreate the DB file from scratch and enable WAL.
        import os
        for suffix in ("", "-wal", "-shm", "-journal"):
            try:
                os.remove(db_path + suffix)
            except FileNotFoundError:
                pass
        helper = sqlite3.connect(db_path, isolation_level=None, timeout=5)
        helper.execute("PRAGMA journal_mode=WAL")
        helper.execute("CREATE TABLE kv (k INT PRIMARY KEY, v INT)")
        inserted_keys = {
            op.key for txn in skeleton.transactions for op in txn.ops
            if op.kind == OpKind.INSERT
        }
        for k in range(skeleton.n_keys):
            if k in inserted_keys:
                continue
            helper.execute("INSERT INTO kv (k, v) VALUES (?, 0)", (k,))

        completed: set[int] = set()
        for ev_idx, event in enumerate(schedule):
            kind = event[0]
            tid = event[1]
            if kind == "begin":
                if tid in completed or tid in conns:
                    obs.error = (obs.error or "") + (
                        f" event #{ev_idx}: begin tx{tid} after "
                        f"{'completion' if tid in completed else 'prior begin'};")
                    continue
                if obs.aborted.get(tid):
                    continue
                c = sqlite3.connect(db_path, isolation_level=None, timeout=5)
                conns[tid] = c
                obs.start_ns[tid] = time.perf_counter_ns()
                begin_kind = "BEGIN IMMEDIATE" if _tx_is_writer(tid) else "BEGIN"
                try:
                    c.execute(begin_kind)
                except sqlite3.OperationalError as e:
                    obs.aborted[tid] = True
                    obs.error = (obs.error or "") + (
                        f" event #{ev_idx}: begin tx{tid} ({begin_kind}): {e};")
            elif kind == "op":
                if tid in completed:
                    obs.error = (obs.error or "") + (
                        f" event #{ev_idx}: op on completed tx{tid};")
                    continue
                if obs.aborted.get(tid) or tid not in conns:
                    obs.error = (obs.error or "") + (
                        f" event #{ev_idx}: op on tx{tid} that "
                        f"{'is aborted' if obs.aborted.get(tid) else 'has no connection'};")
                    continue
                op_idx = event[2]
                if op_idx >= len(skeleton.transactions[tid].ops):
                    obs.error = (obs.error or "") + (
                        f" event #{ev_idx}: op_idx {op_idx} out of range "
                        f"for tx{tid};")
                    continue
                op = skeleton.transactions[tid].ops[op_idx]
                _execute_op_sqlite_extended(conns[tid], tid, op_idx, op, obs)
            elif kind == "commit":
                if tid in completed:
                    obs.error = (obs.error or "") + (
                        f" event #{ev_idx}: double commit tx{tid};")
                    continue
                if tid not in conns:
                    obs.error = (obs.error or "") + (
                        f" event #{ev_idx}: commit tx{tid} without begin;")
                    continue
                if obs.aborted.get(tid):
                    try:
                        conns[tid].execute("ROLLBACK")
                    except Exception:  # noqa: BLE001
                        pass
                    obs.commit_ns[tid] = time.perf_counter_ns()
                    completed.add(tid)
                    continue
                try:
                    conns[tid].execute("COMMIT")
                    obs.commit_ns[tid] = time.perf_counter_ns()
                except Exception as e:  # noqa: BLE001
                    obs.aborted[tid] = True
                    obs.commit_ns[tid] = time.perf_counter_ns()
                    obs.error = (obs.error or "") + f" commit tx{tid}: {e};"
                completed.add(tid)
            elif kind == "rollback":
                if tid in completed:
                    obs.error = (obs.error or "") + (
                        f" event #{ev_idx}: double rollback tx{tid};")
                    continue
                if tid not in conns:
                    obs.error = (obs.error or "") + (
                        f" event #{ev_idx}: rollback tx{tid} without begin;")
                    continue
                try:
                    conns[tid].execute("ROLLBACK")
                except Exception:  # noqa: BLE001
                    pass
                obs.aborted[tid] = True
                obs.commit_ns[tid] = time.perf_counter_ns()
                completed.add(tid)
            else:
                obs.error = (obs.error or "") + (
                    f" event #{ev_idx}: unknown event kind {kind!r};")

        # Final-state read.
        try:
            cur = helper.execute("SELECT k, v FROM kv")
            for row in cur.fetchall():
                obs.final_state[row[0]] = row[1]
        except sqlite3.Error as e:
            obs.error = (obs.error or "") + f" final-state read: {e};"
    finally:
        for c in conns.values():
            try:
                c.close()
            except Exception:  # noqa: BLE001
                pass
        if helper is not None:
            try:
                helper.close()
            except Exception:  # noqa: BLE001
                pass
    return obs


def _execute_op_sqlite_extended(conn, tid: int, op_idx: int,
                                op: Op, obs: Observation) -> None:
    """Like _execute_op (sqlite), plus INSERT and DELETE."""
    try:
        if op.kind == OpKind.READ:
            cur = conn.execute("SELECT v FROM kv WHERE k = ?", (op.key,))
            row = cur.fetchone()
            obs.reads[(tid, op_idx)] = row[0] if row else None
        elif op.kind == OpKind.WRITE:
            conn.execute("UPDATE kv SET v = ? WHERE k = ?", (op.value, op.key))
        elif op.kind == OpKind.INSERT:
            conn.execute("INSERT INTO kv (k, v) VALUES (?, ?)",
                         (op.key, op.value))
        elif op.kind == OpKind.DELETE:
            conn.execute("DELETE FROM kv WHERE k = ?", (op.key,))
        elif op.kind == OpKind.PREDICATE_READ:
            where = predicate_to_sql(op.predicate)
            cur = conn.execute(f"SELECT k, v FROM kv WHERE {where} ORDER BY k")
            obs.predicate_reads[(tid, op_idx)] = [tuple(r) for r in cur.fetchall()]
        elif op.kind == OpKind.ABORT:
            pass
    except sqlite3.Error as e:
        obs.aborted[tid] = True
        obs.error = (obs.error or "") + f" tx{tid} op{op_idx}: {e};"


def run_noop_sut(skeleton: Skeleton) -> Observation:
    """Reference broken SUT: returns 0 for every read, accepts every
    write silently, never aborts, and leaves the DB unchanged. Used as
    a negative control: with the write-persistence post-check the
    oracle should flag this as broken even though its read pattern
    mimics a real SI run.
    """
    obs = Observation(skeleton=skeleton, sut="noop-stub")
    for tid, txn in enumerate(skeleton.transactions):
        obs.aborted[tid] = False
        for j, op in enumerate(txn.ops):
            if op.kind == OpKind.READ:
                obs.reads[(tid, j)] = 0
            elif op.kind == OpKind.PREDICATE_READ:
                # Stub returns the empty result set for any predicate.
                obs.predicate_reads[(tid, j)] = []
    for k in range(skeleton.n_keys):
        obs.final_state[k] = 0
    return obs


def run_postgres(
    skeleton: Skeleton,
    dsn: str = "postgresql://localhost/jepsen_smt_redteam",
    isolation: str = "REPEATABLE READ",
) -> Observation:
    """Run skeleton against PostgreSQL.

    isolation: "READ COMMITTED", "REPEATABLE READ" (= SI), or "SERIALIZABLE" (SSI).
    statement_timeout and lock_timeout are set per connection (in autocommit
    mode, before the tx starts) so a blocked WW-conflict will raise rather
    than hang forever. The isolation level is set as a connection attribute.
    """
    import psycopg
    from psycopg import IsolationLevel

    obs = Observation(skeleton=skeleton, sut=f"postgres-{isolation.lower().replace(' ','-')}")
    conns: list = []
    helper = None

    iso_enum = getattr(IsolationLevel, _PG_ISOLATION_MAP[isolation])

    try:
        helper = psycopg.connect(dsn, autocommit=True)
        with helper.cursor() as cur:
            cur.execute("DROP TABLE IF EXISTS kv")
            cur.execute("CREATE TABLE kv (k INT PRIMARY KEY, v INT)")
            for k in range(skeleton.n_keys):
                cur.execute("INSERT INTO kv (k, v) VALUES (%s, 0)", (k,))

        for _ in skeleton.transactions:
            c = psycopg.connect(dsn)
            # In autocommit, set session-level timeouts, then disable autocommit.
            c.autocommit = True
            with c.cursor() as cur:
                cur.execute("SET statement_timeout = 500")
                cur.execute("SET lock_timeout = 500")
            c.autocommit = False
            c.isolation_level = iso_enum
            conns.append(c)

        for tid in range(skeleton.n_txns):
            obs.aborted[tid] = False

        max_ops = max(len(t.ops) for t in skeleton.transactions)
        started: set[int] = set()
        for round_idx in range(max_ops):
            for tid, txn in enumerate(skeleton.transactions):
                if round_idx >= len(txn.ops) or obs.aborted.get(tid):
                    continue
                if tid not in started:
                    obs.start_ns[tid] = time.perf_counter_ns()
                    started.add(tid)
                op = txn.ops[round_idx]
                _execute_op_pg(conns[tid], tid, round_idx, op, obs)

        for tid, txn in enumerate(skeleton.transactions):
            if obs.aborted.get(tid):
                try:
                    conns[tid].rollback()
                except Exception:  # noqa: BLE001
                    pass
                obs.commit_ns.setdefault(tid, time.perf_counter_ns())
                continue
            explicit_abort = any(o.kind == OpKind.ABORT for o in txn.ops)
            try:
                if explicit_abort:
                    conns[tid].rollback()
                    obs.aborted[tid] = True
                else:
                    conns[tid].commit()
                obs.commit_ns[tid] = time.perf_counter_ns()
            except Exception as e:  # noqa: BLE001
                obs.aborted[tid] = True
                obs.commit_ns[tid] = time.perf_counter_ns()
                obs.error = (obs.error or "") + f" commit tx{tid}: {e};"

        # Final-state read: visible kv state after all commits. The
        # helper connection is autocommit and outside any tx, so it sees
        # the post-commit state.
        try:
            with helper.cursor() as cur:
                cur.execute("SELECT k, v FROM kv")
                for row in cur.fetchall():
                    obs.final_state[row[0]] = row[1]
        except Exception as e:  # noqa: BLE001
            obs.error = (obs.error or "") + f" final-state read: {e};"
    finally:
        for c in conns:
            try:
                c.close()
            except Exception:  # noqa: BLE001
                pass
        if helper is not None:
            try:
                helper.close()
            except Exception:  # noqa: BLE001
                pass

    return obs


# ---------- Per-op execution helpers ----------

def _execute_op(conn, tid: int, op_idx: int, op: Op, obs: Observation) -> None:
    try:
        if op.kind == OpKind.READ:
            cur = conn.execute("SELECT v FROM kv WHERE k = ?", (op.key,))
            row = cur.fetchone()
            obs.reads[(tid, op_idx)] = row[0] if row else None
        elif op.kind == OpKind.WRITE:
            conn.execute("UPDATE kv SET v = ? WHERE k = ?", (op.value, op.key))
        elif op.kind == OpKind.PREDICATE_READ:
            where = predicate_to_sql(op.predicate)
            cur = conn.execute(f"SELECT k, v FROM kv WHERE {where} ORDER BY k")
            obs.predicate_reads[(tid, op_idx)] = [tuple(r) for r in cur.fetchall()]
        elif op.kind == OpKind.ABORT:
            pass
    except sqlite3.OperationalError as e:
        obs.aborted[tid] = True
        obs.error = (obs.error or "") + f" tx{tid} op{op_idx}: {e};"


def _execute_op_pg(conn, tid: int, op_idx: int, op: Op, obs: Observation) -> None:
    try:
        with conn.cursor() as cur:
            if op.kind == OpKind.READ:
                cur.execute("SELECT v FROM kv WHERE k = %s", (op.key,))
                row = cur.fetchone()
                obs.reads[(tid, op_idx)] = row[0] if row else None
            elif op.kind == OpKind.WRITE:
                cur.execute("UPDATE kv SET v = %s WHERE k = %s", (op.value, op.key))
            elif op.kind == OpKind.PREDICATE_READ:
                where = predicate_to_sql(op.predicate)
                cur.execute(f"SELECT k, v FROM kv WHERE {where} ORDER BY k")
                obs.predicate_reads[(tid, op_idx)] = [tuple(r) for r in cur.fetchall()]
            elif op.kind == OpKind.ABORT:
                pass
    except Exception as e:  # noqa: BLE001
        obs.aborted[tid] = True
        obs.error = (obs.error or "") + f" tx{tid} op{op_idx}: {e};"
