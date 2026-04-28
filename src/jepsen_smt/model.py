"""Adya-style SI encoding of transaction histories in Z3.

Skeletons (a list of transactions, each with a sequence of read/write/abort
operations) are encoded as Z3 constraints over per-transaction
start/commit timestamps and per-read-op read-from variables. The
resulting solver instance can be queried for:

- *witness mode*: a model whose history exhibits a target anomaly
  (write-skew, G2-item, …) consistent with SI semantics.
- *edge mode (simple)*: a legal history that is one mutation away from
  exhibiting a target anomaly.

The encoding is deliberately small (Adya-level abstraction): per-tx
timestamps + read-from. We do not model per-row MVCC versions or
storage internals — that's the granularity Kyle's earlier attempt
stalled on.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional

import z3


# ---------- Skeleton types ----------

class OpKind(Enum):
    READ = "r"
    WRITE = "w"
    ABORT = "abort"
    PREDICATE_READ = "pr"
    INSERT = "insert"
    DELETE = "delete"


# Sentinel values for the row-existence semantics used by E13's encoding
# and the Elle bridge. UNBORN = key has never existed; DEAD = key was
# inserted then deleted. Both are distinct from "value is 0" (which means
# "the row exists with value zero"). The harness uses NULL (None in Python)
# in observations to mark UNBORN, and the value None in obs.reads or
# absence in predicate_reads' result-set to mark DEAD-or-UNBORN.
UNBORN = "<unborn>"
DEAD = "<dead>"


# A predicate over (key, value) rows. Encoded as a tuple for hashability;
# the first element is the discriminator. Field references are 'k' or 'v'.
#
#   ('all',)                       : every row matches
#   ('eq', 'k'|'v', val)           : field == val
#   ('neq', 'k'|'v', val)          : field != val
#   ('gt', 'k'|'v', val)           : field > val
#   ('lt', 'k'|'v', val)           : field < val
#   ('range', 'k'|'v', lo, hi)     : lo <= field <= hi
#   ('in_set', 'k'|'v', (v1, ...)) : field in the given set
Predicate = tuple


def predicate_matches(pred: Predicate, k: int, v: int) -> bool:
    """Evaluate the predicate against a (k, v) row."""
    if pred[0] == "all":
        return True
    field = k if pred[1] == "k" else v
    op = pred[0]
    if op == "eq":
        return field == pred[2]
    if op == "neq":
        return field != pred[2]
    if op == "gt":
        return field > pred[2]
    if op == "lt":
        return field < pred[2]
    if op == "range":
        return pred[2] <= field <= pred[3]
    if op == "in_set":
        return field in pred[2]
    raise ValueError(f"unknown predicate kind: {op}")


def _validate_int(x, where: str) -> int:
    """Reject non-integer predicate values to prevent SQL injection.
    Per RED_TEAM_PREDICATE_B: f-string interpolation of arbitrary values
    in predicate_to_sql allowed string-injection attacks. Predicate values
    are spec'd to be ints; enforce that contract here."""
    if isinstance(x, bool) or not isinstance(x, int):
        raise ValueError(
            f"predicate value at {where} must be int, got {type(x).__name__}: {x!r}"
        )
    return x


def predicate_to_sql(pred: Predicate) -> str:
    """Generate a SQL WHERE clause body (without the WHERE keyword).

    All predicate values are validated as integers before interpolation,
    eliminating the SQL-injection class. The 'col' (field) reference is
    restricted to the literals 'k' or 'v'.
    """
    if pred[0] == "all":
        return "1 = 1"
    op = pred[0]
    col = pred[1]
    if col not in ("k", "v"):
        raise ValueError(f"predicate field must be 'k' or 'v', got {col!r}")
    if op == "eq":
        return f"{col} = {_validate_int(pred[2], 'eq')}"
    if op == "neq":
        return f"{col} <> {_validate_int(pred[2], 'neq')}"
    if op == "gt":
        return f"{col} > {_validate_int(pred[2], 'gt')}"
    if op == "lt":
        return f"{col} < {_validate_int(pred[2], 'lt')}"
    if op == "range":
        return (f"{col} BETWEEN {_validate_int(pred[2], 'range.lo')} "
                f"AND {_validate_int(pred[3], 'range.hi')}")
    if op == "in_set":
        if not pred[2]:
            # Empty IN-set matches nothing; emit a constant-false predicate
            # rather than the SQL-illegal "v IN ()". Aligns with
            # predicate_matches which returns False for any row.
            # Per RED_TEAM_E13_ROUND2 finding 3.
            return "1 = 0"
        items = ", ".join(str(_validate_int(x, "in_set.element"))
                          for x in pred[2])
        return f"{col} IN ({items})"
    raise ValueError(f"unknown predicate kind: {op}")


def canonicalize_predicate(pred: Predicate) -> Predicate:
    """Return a canonical form so semantically-equal predicates compare
    equal as tuples. Per RED_TEAM_PREDICATE_B finding: phantom detector
    used raw tuple equality, missing ('range', f, x, x) ≡ ('eq', f, x)
    and ('in_set', f, (1,2)) ≡ ('in_set', f, (2,1)).
    """
    if not pred:
        return pred
    op = pred[0]
    if op == "range" and len(pred) == 4 and pred[2] == pred[3]:
        return ("eq", pred[1], pred[2])
    if op == "in_set":
        elems = tuple(sorted(set(pred[2])))
        if len(elems) == 1:
            return ("eq", pred[1], elems[0])
        return ("in_set", pred[1], elems)
    return pred


@dataclass(frozen=True)
class Op:
    kind: OpKind
    key: Optional[int] = None
    value: Optional[int] = None
    predicate: Optional[Predicate] = None

    @classmethod
    def r(cls, key: int) -> "Op":
        return cls(OpKind.READ, key=key)

    @classmethod
    def w(cls, key: int, value: int) -> "Op":
        return cls(OpKind.WRITE, key=key, value=value)

    @classmethod
    def abort(cls) -> "Op":
        return cls(OpKind.ABORT)

    @classmethod
    def pr(cls, predicate: Predicate) -> "Op":
        return cls(OpKind.PREDICATE_READ, predicate=predicate)

    @classmethod
    def insert(cls, key: int, value: int) -> "Op":
        return cls(OpKind.INSERT, key=key, value=value)

    @classmethod
    def delete(cls, key: int) -> "Op":
        return cls(OpKind.DELETE, key=key)


@dataclass
class Transaction:
    tid: int
    ops: list[Op]


@dataclass
class Skeleton:
    transactions: list[Transaction]
    n_keys: int

    @property
    def n_txns(self) -> int:
        return len(self.transactions)

    def reads(self, tid: int) -> list[tuple[int, Op]]:
        """[(op_idx, op), ...] reads in tx tid."""
        return [(j, o) for j, o in enumerate(self.transactions[tid].ops)
                if o.kind == OpKind.READ]

    def writes(self, tid: int) -> list[tuple[int, Op]]:
        return [(j, o) for j, o in enumerate(self.transactions[tid].ops)
                if o.kind == OpKind.WRITE]

    def writers_of(self, key: int) -> list[int]:
        """Tx ids that contain a write to key."""
        return [t.tid for t in self.transactions
                if any(o.kind == OpKind.WRITE and o.key == key for o in t.ops)]


# ---------- SI encoding ----------

@dataclass
class SIEncoding:
    """Z3 variables and constraints for a skeleton under SI semantics."""

    skeleton: Skeleton
    solver: z3.Solver
    start_ts: list  # start_ts[i] : Int
    commit_ts: list  # commit_ts[i] : Int
    aborted: list  # aborted[i] : Bool
    reads_from: dict  # (tid, op_idx) -> Int

    @classmethod
    def build(cls, skeleton: Skeleton, solver: Optional[z3.Solver] = None) -> "SIEncoding":
        s = solver if solver is not None else z3.Solver()
        N = skeleton.n_txns
        TS = max(2 * N + 2, 6)  # timestamp domain bound

        start_ts = [z3.Int(f"start_{i}") for i in range(N)]
        commit_ts = [z3.Int(f"commit_{i}") for i in range(N)]
        aborted = [z3.Bool(f"aborted_{i}") for i in range(N)]

        # Bounds and ordering.
        for i in range(N):
            s.add(start_ts[i] >= 0, start_ts[i] < TS)
            s.add(commit_ts[i] >= 0, commit_ts[i] < TS)
            s.add(start_ts[i] < commit_ts[i])
        s.add(z3.Distinct(*commit_ts))
        s.add(z3.Distinct(*start_ts))

        # Aborted flag follows skeleton (for now: deterministic).
        for i, txn in enumerate(skeleton.transactions):
            has_abort = any(o.kind == OpKind.ABORT for o in txn.ops)
            s.add(aborted[i] == bool(has_abort))

        # reads_from[(i, j)] : Int — which tx (id) provides the value
        #   read by op j of tx i, or -1 for "initial value".
        reads_from: dict = {}
        for i, txn in enumerate(skeleton.transactions):
            for j, op in enumerate(txn.ops):
                if op.kind != OpKind.READ:
                    continue
                rf = z3.Int(f"rf_{i}_{j}")
                reads_from[(i, j)] = rf

                writers = [k for k in skeleton.writers_of(op.key) if k != i]
                # rf must be -1 or one of the writers.
                s.add(z3.Or(rf == -1, *[rf == k for k in writers]) if writers
                      else rf == -1)

                # If rf == k: tx k commits before i starts, k not aborted,
                # and no other writer of op.key commits between k and i's start.
                for k in writers:
                    s.add(z3.Implies(
                        rf == k,
                        z3.And(
                            commit_ts[k] < start_ts[i],
                            z3.Not(aborted[k]),
                            *[
                                z3.Or(commit_ts[m] <= commit_ts[k],
                                      commit_ts[m] >= start_ts[i],
                                      aborted[m])
                                for m in writers if m != k
                            ],
                        ),
                    ))

                # If rf == -1: no committed writer of op.key before i starts.
                if writers:
                    s.add(z3.Implies(
                        rf == -1,
                        z3.And(*[
                            z3.Or(commit_ts[k] >= start_ts[i], aborted[k])
                            for k in writers
                        ]),
                    ))

        # SI write-write conflict prevention: two committed concurrent
        # transactions cannot both write the same key. Includes WRITE,
        # INSERT, and DELETE — concurrent INSERTs of the same key, or
        # an INSERT/DELETE pair, also conflict (per
        # RED_TEAM_INSERT_DELETE recommendation 2).
        _WRITING_KINDS = (OpKind.WRITE, OpKind.INSERT, OpKind.DELETE)
        for i in range(N):
            for k in range(i + 1, N):
                shared = (
                    {o.key for o in skeleton.transactions[i].ops if o.kind in _WRITING_KINDS}
                    & {o.key for o in skeleton.transactions[k].ops if o.kind in _WRITING_KINDS}
                )
                if not shared:
                    continue
                s.add(z3.Implies(
                    z3.And(z3.Not(aborted[i]), z3.Not(aborted[k])),
                    z3.Not(z3.And(start_ts[i] < commit_ts[k],
                                  start_ts[k] < commit_ts[i])),
                ))

        return cls(skeleton, s, start_ts, commit_ts, aborted, reads_from)

    # ---------- Convenience predicates ----------

    def concurrent(self, i: int, k: int):
        """Z3 predicate: tx i and tx k overlap."""
        return z3.And(self.start_ts[i] < self.commit_ts[k],
                      self.start_ts[k] < self.commit_ts[i])

    def both_committed(self, i: int, k: int):
        return z3.And(z3.Not(self.aborted[i]), z3.Not(self.aborted[k]))


# ---------- Anomaly predicates ----------
#
# Each predicate returns a Z3 expression that is True iff the model
# exhibits the named anomaly on the given skeleton. They are composed
# from the SIEncoding's variables.

def write_skew(enc: SIEncoding) -> z3.BoolRef:
    """Two committed concurrent txs sharing a read key, writing disjoint keys.

    Detection criterion (over models): exists pair (i, k) such that
      - both committed
      - they overlap in time
      - they read at least one common key
      - they write disjoint keys (already enforced for legality by SI)
      - neither sees the other's writes for the shared read key
        (because they're concurrent — the reads_from for the shared
        key cannot be the other tx).
    """
    sk = enc.skeleton
    clauses = []
    for i in range(sk.n_txns):
        for k in range(i + 1, sk.n_txns):
            reads_i = {o.key for j, o in sk.reads(i)}
            reads_k = {o.key for j, o in sk.reads(k)}
            writes_i = {o.key for j, o in sk.writes(i)}
            writes_k = {o.key for j, o in sk.writes(k)}
            shared_reads = reads_i & reads_k
            disjoint_writes = bool(writes_i and writes_k) and not (writes_i & writes_k)
            if not shared_reads or not disjoint_writes:
                continue
            # Each must write at least one key the other reads (otherwise
            # there's no read-write conflict to skew on).
            ww_anti_i_k = bool(writes_i & reads_k)
            ww_anti_k_i = bool(writes_k & reads_i)
            if not (ww_anti_i_k and ww_anti_k_i):
                continue
            clauses.append(z3.And(
                enc.both_committed(i, k),
                enc.concurrent(i, k),
            ))
    return z3.Or(*clauses) if clauses else z3.BoolVal(False)


def g2_item(enc: SIEncoding) -> z3.BoolRef:
    """Two-tx anti-dependency cycle on items.

    Practical instance: tx i reads key a, writes key b; tx k reads b,
    writes a; both committed concurrent.
    """
    sk = enc.skeleton
    clauses = []
    for i in range(sk.n_txns):
        for k in range(sk.n_txns):
            if i == k:
                continue
            reads_i = {o.key for j, o in sk.reads(i)}
            reads_k = {o.key for j, o in sk.reads(k)}
            writes_i = {o.key for j, o in sk.writes(i)}
            writes_k = {o.key for j, o in sk.writes(k)}
            # i reads X, writes Y; k reads Y, writes X (anti-dep cycle on items)
            cross_a = reads_i & writes_k     # i reads what k writes
            cross_b = reads_k & writes_i     # k reads what i writes
            if not (cross_a and cross_b):
                continue
            clauses.append(z3.And(
                enc.both_committed(i, k),
                enc.concurrent(i, k),
            ))
    return z3.Or(*clauses) if clauses else z3.BoolVal(False)


# ---------- History extraction ----------

@dataclass
class History:
    """A concrete schedule + observations recoverable from a Z3 model."""

    skeleton: Skeleton
    start_ts: list[int]
    commit_ts: list[int]
    aborted: list[bool]
    reads_from: dict[tuple[int, int], int]

    def schedule(self) -> list[tuple[int, int]]:
        """Return ops in execution order: list of (tid, op_idx).

        Ordering rule: each op of tx i is placed within tx i's
        [start_ts, commit_ts] window in program order. We sort
        transactions by start_ts and serialize ops within a tx by
        op-index, then interleave by start_ts.
        """
        N = self.skeleton.n_txns
        ordered_txns = sorted(range(N), key=lambda i: self.start_ts[i])
        out: list[tuple[int, int]] = []
        for tid in ordered_txns:
            for j, _ in enumerate(self.skeleton.transactions[tid].ops):
                out.append((tid, j))
        return out


def extract_history(enc: SIEncoding, model) -> History:
    """Pull a History out of a Z3 model."""
    N = enc.skeleton.n_txns
    start = [model[enc.start_ts[i]].as_long() for i in range(N)]
    commit = [model[enc.commit_ts[i]].as_long() for i in range(N)]
    abrt = [bool(model[enc.aborted[i]]) for i in range(N)]
    rf = {key: model[var].as_long() for key, var in enc.reads_from.items()}
    return History(enc.skeleton, start, commit, abrt, rf)
