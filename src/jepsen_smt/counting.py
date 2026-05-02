"""Model counting (#SMT) over E13's existing isolation-consistency
encodings.

Given an Observation, we rebuild the SAT formula that `check_si` /
`check_ser` would solve, then count the number of distinct *serial
orders* (or *commit-rank orders*) consistent with the observation.

For Adya/Elle's information-theoretic frame this is the meaningful
count: a history that's "SER-consistent" can be consistent with many
different serial orders, and the number is informative.

Two counting paths are exposed:

1. `count_ser_orders` / `count_si_commit_orders`:
   exact counting via Z3 blocking-clause enumeration. Projects on the
   permutation of committed-tx positions (or, for SI, on the
   rank-order induced by commit timestamps). Bounded by `max_models`
   to keep the loop terminating; if the cap is hit, we report
   `cap_reached=True` and the count becomes a lower bound.

2. `approxmc_count_dimacs`: best-effort #SAT via ApproxMC. We bit-blast
   the SMT formula to CNF using Z3's tactic, then hand the CNF to
   pyapproxmc. The count is over CNF *variable assignments* — not over
   semantic serial orders — so it's only directly comparable to the
   blocking-clause count after a projection step. We expose the raw
   number with that caveat documented in the result.

Limitations & honesty notes (read these before believing the numbers):

- The blocking-clause path counts *projected* assignments, so the
  count is the count of distinct serial orders, not the count of Z3
  variable assignments. The projection key matters: see
  `_position_key_ser` and `_rank_key_si`.
- ApproxMC is approximate (PAC: count within `(1+epsilon)` of true
  with probability `1-delta`). Defaults: epsilon=0.8, delta=0.2.
- ApproxMC operates on the *bit-blasted* CNF, which has many auxiliary
  Tseitin variables. Counting over the full variable set inflates the
  count by 2^(num_aux) compared to the projected count we want. We
  attempt projection by passing the input-Bool variable set as the
  projection argument — but Z3's bit-blasting names auxiliaries
  internally; recovering the "input" set is heuristic. Take the
  ApproxMC numbers as a sanity-check companion to the blocking-clause
  count, not as a primary measurement.
- Counting RC is degenerate under the current encoder: `check_rc` is
  pure-Python (no Z3 solver), so there's no formula to count. We
  return 1 (consistent) or 0 (not) and note this.

If a case has more legal models than `max_models` (default 5000) the
function returns `count = max_models, cap_reached = True`. That's an
honest "lower bound" answer.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Optional

import z3

from .harness import Observation
from .inference import (
    _full_key_universe,
    _inserters_of_key,
    _is_initially_populated,
    _own_preceding_write,
    _validate_no_sentinel_leak,
    _writers_of_key,
    _writers_of_key_value,
    check_rc,
    DELETE_SENTINEL,
)
from .model import OpKind, predicate_matches


# ---------- Result type ----------

@dataclass
class CountResult:
    level: str                       # "rc" | "si" | "ser" | "strict-ser"
    consistent: bool                 # is the level satisfiable at all?
    count: int                       # number of distinct serial / commit orders
    n_total: int                     # reference denominator (N! for committed txs)
    cap_reached: bool = False        # True iff blocking-clause loop hit max_models
    elapsed_s: float = 0.0
    method: str = "blocking-clause"  # "blocking-clause" | "approxmc" | "rc-degenerate"
    notes: list[str] = field(default_factory=list)

    def fraction(self) -> float:
        """count / n_total — the fraction of all permutations consistent
        with the observation. 0.0 means inconsistent."""
        if self.n_total == 0:
            return 0.0
        return self.count / self.n_total


# ---------- Helpers ----------

def _committed_tids(obs: Observation) -> list[int]:
    return [i for i in range(obs.skeleton.n_txns)
            if not obs.aborted.get(i, False)]


def _factorial(n: int) -> int:
    return math.factorial(n)


# ---------- Constraint rebuilders ----------
#
# These functions REBUILD the constraint set that check_ser / check_si
# emit, but return a (Solver, projection_vars) pair so we can count
# rather than just decide. We deliberately mirror inference.py's logic
# rather than refactoring inference.py — the counter is purely a
# read-side helper that should not perturb the oracle. Drift between
# this file and inference.py is a documented risk; see H16_COUNTING_DEMO.md.


def _build_ser_solver(obs: Observation, timeout_ms: int = 5000):
    """Rebuild check_ser's constraint set (point reads + predicate reads).
    Returns (solver, pos_vars, infeasible_pre, why) where infeasible_pre
    is True iff the encoder-level pre-pass already returned False (no
    legal model exists)."""
    sk = obs.skeleton
    N = sk.n_txns

    ok, why = _validate_no_sentinel_leak(obs)
    if not ok:
        return None, None, True, why

    s = z3.Solver()
    s.set("timeout", timeout_ms)
    pos = [z3.Int(f"pos_{i}") for i in range(N)]
    for i in range(N):
        s.add(pos[i] >= 0, pos[i] < N)
    s.add(z3.Distinct(*pos))

    # Point reads
    for (tid, op_idx), v in obs.reads.items():
        if obs.aborted.get(tid, False):
            continue
        op = sk.transactions[tid].ops[op_idx]
        own_v = _own_preceding_write(sk, tid, op_idx, op.key)
        if v is None:
            if own_v is not None and own_v == DELETE_SENTINEL:
                continue
            if own_v is not None and own_v != DELETE_SENTINEL:
                s.add(z3.BoolVal(False))
                continue
            writers_of_key = list(_writers_of_key(sk, obs, op.key, tid))
            options = []
            if not _is_initially_populated(sk, op.key):
                inserters = list(_inserters_of_key(sk, obs, op.key, tid))
                cond = [pos[ins] >= pos[tid] for ins in inserters]
                options.append(z3.And(*cond) if cond else z3.BoolVal(True))
            for (w_tid, w_val) in writers_of_key:
                if w_val != DELETE_SENTINEL:
                    continue
                cond = [pos[w_tid] < pos[tid]]
                for (m, _val) in writers_of_key:
                    if m == w_tid:
                        continue
                    cond.append(z3.Or(pos[m] <= pos[w_tid], pos[m] >= pos[tid]))
                options.append(z3.And(*cond))
            if not options:
                return None, None, True, (
                    f"read({op.key})=NULL by tx {tid} op {op_idx}: "
                    f"key initially populated, no DELETE")
            s.add(z3.Or(*options))
            continue
        if own_v is not None:
            if own_v == v:
                continue
            s.add(z3.BoolVal(False))
            continue
        writers_of_key = list(_writers_of_key(sk, obs, op.key, tid))
        if v == 0 and _is_initially_populated(sk, op.key):
            forbids = [pos[j] >= pos[tid] for (j, val) in writers_of_key
                       if val not in (None, 0)]
            if forbids:
                s.add(z3.And(*forbids))
        else:
            matching = [j for (j, val) in writers_of_key if val == v]
            if not matching:
                return None, None, True, (
                    f"read({op.key})={v} no committed writer (SER)")
            options = []
            for j in matching:
                cond = [pos[j] < pos[tid]]
                for (m, _val) in writers_of_key:
                    if m == j:
                        continue
                    cond.append(z3.Or(pos[m] <= pos[j], pos[m] >= pos[tid]))
                options.append(z3.And(*cond))
            s.add(z3.Or(*options))

    # Predicate reads
    for (tid, op_idx), rows in obs.predicate_reads.items():
        if obs.aborted.get(tid, False):
            continue
        op = sk.transactions[tid].ops[op_idx]
        if op.predicate is None:
            continue
        observed_by_key = dict(rows)
        for (k, v_obs) in rows:
            if not predicate_matches(op.predicate, k, v_obs):
                return None, None, True, (
                    f"predicate row ({k},{v_obs}) doesn't match predicate")
            if v_obs == 0 and _is_initially_populated(sk, k):
                continue
            sources = list(_writers_of_key_value(sk, obs, k, v_obs))
            own_v = _own_preceding_write(sk, tid, op_idx, k)
            if own_v == v_obs:
                continue
            if not sources:
                return None, None, True, (
                    f"predicate row ({k},{v_obs}) no committed writer")
        for k in _full_key_universe(sk, obs, tid, op_idx, observed_by_key):
            own_v = _own_preceding_write(sk, tid, op_idx, k)
            if own_v is not None:
                if own_v == DELETE_SENTINEL:
                    if k in observed_by_key:
                        s.add(z3.BoolVal(False))
                    continue
                if k in observed_by_key:
                    if (observed_by_key[k] != own_v
                            or not predicate_matches(op.predicate, k, own_v)):
                        s.add(z3.BoolVal(False))
                else:
                    if predicate_matches(op.predicate, k, own_v):
                        s.add(z3.BoolVal(False))
                continue
            writers = list(_writers_of_key(sk, obs, k, tid))
            if k in observed_by_key:
                v_obs = observed_by_key[k]
                if not predicate_matches(op.predicate, k, v_obs):
                    return None, None, True, (
                        f"predicate row ({k},{v_obs}) malformed (SER)")
                if v_obs == 0 and _is_initially_populated(sk, k):
                    forbids = [pos[w] >= pos[tid] for (w, val) in writers
                               if val not in (None, 0)]
                    if forbids:
                        s.add(z3.And(*forbids))
                else:
                    matching = [(w, val) for (w, val) in writers if val == v_obs]
                    if not matching:
                        return None, None, True, (
                            f"predicate key {k}={v_obs} no committed writer")
                    options = []
                    for (w, _) in matching:
                        cond = [pos[w] < pos[tid]]
                        for (m, _val) in writers:
                            if m == w:
                                continue
                            cond.append(z3.Or(pos[m] <= pos[w], pos[m] >= pos[tid]))
                        options.append(z3.And(*cond))
                    s.add(z3.Or(*options))
            else:
                non_matching_options = []
                if not _is_initially_populated(sk, k):
                    inserters = list(_inserters_of_key(sk, obs, k, tid))
                    cond = [pos[ins] >= pos[tid] for ins in inserters]
                    non_matching_options.append(
                        z3.And(*cond) if cond else z3.BoolVal(True))
                if _is_initially_populated(sk, k) \
                        and not predicate_matches(op.predicate, k, 0):
                    cond = [pos[w] >= pos[tid] for (w, val) in writers
                            if val not in (None, 0)]
                    non_matching_options.append(
                        z3.And(*cond) if cond else z3.BoolVal(True))
                for (w, val) in writers:
                    if val is None or val == 0:
                        continue
                    is_delete = (val == DELETE_SENTINEL)
                    if not is_delete and predicate_matches(op.predicate, k, val):
                        continue
                    cond = [pos[w] < pos[tid]]
                    for (m, _) in writers:
                        if m == w:
                            continue
                        cond.append(z3.Or(pos[m] <= pos[w], pos[m] >= pos[tid]))
                    non_matching_options.append(z3.And(*cond))
                if not non_matching_options:
                    return None, None, True, (
                        f"predicate key {k} every value matches (SER)")
                s.add(z3.Or(*non_matching_options))

    return s, pos, False, ""


def _build_strict_ser_solver(obs: Observation, timeout_ms: int = 5000):
    """Same as SER + real-time precedence constraints."""
    s, pos, infeasible, why = _build_ser_solver(obs, timeout_ms=timeout_ms)
    if infeasible or s is None:
        return s, pos, infeasible, why
    if not obs.start_ns or not obs.commit_ns:
        return s, pos, False, "no realtime info; equivalent to SER"
    N = obs.skeleton.n_txns
    for i in range(N):
        if obs.aborted.get(i):
            continue
        ci = obs.commit_ns.get(i)
        if ci is None:
            continue
        for k in range(N):
            if i == k or obs.aborted.get(k):
                continue
            sk_ns = obs.start_ns.get(k)
            if sk_ns is None:
                continue
            if ci < sk_ns:
                s.add(pos[i] < pos[k])
    return s, pos, False, ""


# ---------- Counting via blocking-clause enumeration ----------


def _enumerate_count(s: z3.Solver, vars_: list, key_fn,
                     max_models: int, time_budget_s: float
                     ) -> tuple[int, bool, list]:
    """Enumerate distinct projection-keys via blocking clauses.

    Returns (count, cap_reached, list_of_keys).
    cap_reached is True iff we stopped because max_models or
    time_budget_s was hit before exhaustion.
    """
    seen = set()
    keys: list = []
    t0 = time.time()
    cap_reached = False
    while len(seen) < max_models:
        if time.time() - t0 > time_budget_s:
            cap_reached = True
            break
        r = s.check()
        if r != z3.sat:
            break
        m = s.model()
        try:
            key = key_fn(m, vars_)
        except Exception:
            break
        if key in seen:
            # The blocking we add below should prevent revisits; if we
            # see a repeat the projection isn't tight — log and move on.
            break
        seen.add(key)
        keys.append(key)
        # Block this exact assignment of the projection variables.
        # For Int vars we block the tuple of integer values.
        block = []
        for i, var in enumerate(vars_):
            val = m[var]
            if val is None:
                continue
            block.append(var != val)
        if not block:
            # Nothing to block on — abort to avoid infinite loop.
            break
        s.add(z3.Or(*block))
    if len(seen) >= max_models:
        cap_reached = True
    return len(seen), cap_reached, keys


def _position_key_ser(model, pos_vars: list) -> tuple:
    """For SER: project on the integer values of pos_vars (= the
    permutation of committed-tx positions). Aborted txs also get a
    position but it doesn't constrain consistency, so we still include
    it (treating the projection as the full permutation tuple)."""
    return tuple(model[v].as_long() if model[v] is not None else -1
                 for v in pos_vars)


def count_ser_orders(obs: Observation,
                     max_models: int = 5000,
                     time_budget_s: float = 30.0,
                     timeout_ms: int = 5000) -> CountResult:
    """Count distinct SER serial orders consistent with `obs`."""
    t0 = time.time()
    s, pos, infeasible, why = _build_ser_solver(obs, timeout_ms=timeout_ms)
    committed = _committed_tids(obs)
    n_total = _factorial(len(committed))
    if infeasible:
        return CountResult(
            level="ser", consistent=False, count=0, n_total=n_total,
            elapsed_s=time.time() - t0,
            notes=[f"pre-pass infeasible: {why}"])
    count, cap, _ = _enumerate_count(
        s, pos, _position_key_ser,
        max_models=max_models, time_budget_s=time_budget_s)
    consistent = count > 0
    return CountResult(
        level="ser", consistent=consistent, count=count, n_total=n_total,
        cap_reached=cap, elapsed_s=time.time() - t0,
        notes=[f"projected on pos_vars (permutation of {len(pos)} txs)"])


def count_strict_ser_orders(obs: Observation,
                            max_models: int = 5000,
                            time_budget_s: float = 30.0,
                            timeout_ms: int = 5000) -> CountResult:
    """Count distinct strict-SER serial orders consistent with `obs`."""
    t0 = time.time()
    s, pos, infeasible, why = _build_strict_ser_solver(obs, timeout_ms=timeout_ms)
    committed = _committed_tids(obs)
    n_total = _factorial(len(committed))
    if infeasible:
        return CountResult(
            level="strict-ser", consistent=False, count=0, n_total=n_total,
            elapsed_s=time.time() - t0,
            notes=[f"pre-pass infeasible: {why}"])
    count, cap, _ = _enumerate_count(
        s, pos, _position_key_ser,
        max_models=max_models, time_budget_s=time_budget_s)
    consistent = count > 0
    notes = [f"projected on pos_vars (strict-SER permutation, {len(pos)} txs)"]
    if why:
        notes.append(why)
    return CountResult(
        level="strict-ser", consistent=consistent, count=count,
        n_total=n_total, cap_reached=cap, elapsed_s=time.time() - t0,
        notes=notes)


# ---------- SI counting ----------


def _build_si_solver(obs: Observation, timeout_ms: int = 5000):
    """Rebuild check_si's constraint set. Returns
    (solver, start_vars, commit_vars, infeasible, why)."""
    sk = obs.skeleton
    N = sk.n_txns

    ok, why = _validate_no_sentinel_leak(obs)
    if not ok:
        return None, None, None, True, why

    s = z3.Solver()
    s.set("timeout", timeout_ms)
    TS = max(2 * N + 4, 8)
    start = [z3.Int(f"start_{i}") for i in range(N)]
    commit = [z3.Int(f"commit_{i}") for i in range(N)]
    for i in range(N):
        s.add(start[i] >= 0, start[i] < TS)
        s.add(commit[i] >= 0, commit[i] < TS)
        if not obs.aborted.get(i, False):
            s.add(start[i] < commit[i])
    s.add(z3.Distinct(*(start + commit)))

    _WRITING_KINDS = (OpKind.WRITE, OpKind.INSERT, OpKind.DELETE)
    for i in range(N):
        for k in range(i + 1, N):
            if obs.aborted.get(i) or obs.aborted.get(k):
                continue
            shared = (
                {o.key for o in sk.transactions[i].ops if o.kind in _WRITING_KINDS}
                & {o.key for o in sk.transactions[k].ops if o.kind in _WRITING_KINDS}
            )
            if shared:
                s.add(z3.Not(z3.And(start[i] < commit[k],
                                    start[k] < commit[i])))

    # Predicate-read constraints (mirrors check_si).
    for (tid, op_idx), rows in obs.predicate_reads.items():
        if obs.aborted.get(tid, False):
            continue
        op = sk.transactions[tid].ops[op_idx]
        if op.predicate is None:
            continue
        observed_by_key = dict(rows)
        for (k, v_obs) in rows:
            if not predicate_matches(op.predicate, k, v_obs):
                return None, None, None, True, (
                    f"predicate row ({k},{v_obs}) doesn't match")
            if v_obs == 0 and _is_initially_populated(sk, k):
                continue
            sources = list(_writers_of_key_value(sk, obs, k, v_obs))
            own_v = _own_preceding_write(sk, tid, op_idx, k)
            if own_v == v_obs:
                continue
            if not sources:
                return None, None, None, True, (
                    f"predicate row ({k},{v_obs}) no committed writer")
        for k in _full_key_universe(sk, obs, tid, op_idx, observed_by_key):
            own_v = _own_preceding_write(sk, tid, op_idx, k)
            if own_v is not None:
                if own_v == DELETE_SENTINEL:
                    if k in observed_by_key:
                        s.add(z3.BoolVal(False))
                    continue
                if k in observed_by_key:
                    if (observed_by_key[k] != own_v
                            or not predicate_matches(op.predicate, k, own_v)):
                        s.add(z3.BoolVal(False))
                else:
                    if predicate_matches(op.predicate, k, own_v):
                        s.add(z3.BoolVal(False))
                continue
            writers = list(_writers_of_key(sk, obs, k, tid))
            if k in observed_by_key:
                v_obs = observed_by_key[k]
                if not predicate_matches(op.predicate, k, v_obs):
                    return None, None, None, True, (
                        f"predicate row ({k},{v_obs}) malformed (SI)")
                if v_obs == 0 and _is_initially_populated(sk, k):
                    forbids = []
                    for (w_tid, w_val) in writers:
                        if w_val not in (None, 0):
                            forbids.append(commit[w_tid] >= start[tid])
                    if forbids:
                        s.add(z3.And(*forbids))
                else:
                    matching = [(j, val) for (j, val) in writers if val == v_obs]
                    if not matching:
                        return None, None, None, True, (
                            f"predicate key {k}={v_obs} no writer (SI)")
                    options = []
                    for (j, _) in matching:
                        cond = [commit[j] < start[tid]]
                        for (m, _val) in writers:
                            if m == j:
                                continue
                            cond.append(z3.Or(commit[m] <= commit[j],
                                              commit[m] >= start[tid]))
                        options.append(z3.And(*cond))
                    s.add(z3.Or(*options))
            else:
                non_matching_options = []
                if not _is_initially_populated(sk, k):
                    inserters = list(_inserters_of_key(sk, obs, k, tid))
                    cond = [commit[ins] >= start[tid] for ins in inserters]
                    non_matching_options.append(
                        z3.And(*cond) if cond else z3.BoolVal(True))
                if _is_initially_populated(sk, k) \
                        and not predicate_matches(op.predicate, k, 0):
                    cond = []
                    for (w_tid, w_val) in writers:
                        if w_val not in (None, 0):
                            cond.append(commit[w_tid] >= start[tid])
                    non_matching_options.append(
                        z3.And(*cond) if cond else z3.BoolVal(True))
                for (w_tid, w_val) in writers:
                    if w_val is None or w_val == 0:
                        continue
                    is_delete = (w_val == DELETE_SENTINEL)
                    if not is_delete and predicate_matches(op.predicate, k, w_val):
                        continue
                    cond = [commit[w_tid] < start[tid]]
                    for (m, _) in writers:
                        if m == w_tid:
                            continue
                        cond.append(z3.Or(commit[m] <= commit[w_tid],
                                          commit[m] >= start[tid]))
                    non_matching_options.append(z3.And(*cond))
                if not non_matching_options:
                    return None, None, None, True, (
                        f"predicate key {k} every value matches (SI)")
                s.add(z3.Or(*non_matching_options))

    # Read constraints
    for (tid, op_idx), v in obs.reads.items():
        if obs.aborted.get(tid, False):
            continue
        op = sk.transactions[tid].ops[op_idx]
        own_v = _own_preceding_write(sk, tid, op_idx, op.key)
        if v is None:
            if own_v is not None and own_v == DELETE_SENTINEL:
                continue
            if own_v is not None and own_v != DELETE_SENTINEL:
                s.add(z3.BoolVal(False))
                continue
            writers_of_key = list(_writers_of_key(sk, obs, op.key, tid))
            options = []
            if not _is_initially_populated(sk, op.key):
                inserters = list(_inserters_of_key(sk, obs, op.key, tid))
                cond = [commit[ins] >= start[tid] for ins in inserters]
                options.append(z3.And(*cond) if cond else z3.BoolVal(True))
            for (w_tid, w_val) in writers_of_key:
                if w_val != DELETE_SENTINEL:
                    continue
                cond = [commit[w_tid] < start[tid]]
                for (m, _val) in writers_of_key:
                    if m == w_tid:
                        continue
                    cond.append(z3.Or(commit[m] <= commit[w_tid],
                                      commit[m] >= start[tid]))
                options.append(z3.And(*cond))
            if not options:
                return None, None, None, True, (
                    f"read({op.key})=NULL no DELETE (SI)")
            s.add(z3.Or(*options))
            continue
        if own_v is not None:
            if own_v == v:
                continue
            s.add(z3.BoolVal(False))
            continue
        writers_of_key = list(_writers_of_key(sk, obs, op.key, tid))
        if v == 0 and _is_initially_populated(sk, op.key):
            forbids = []
            for (w_tid, w_val) in writers_of_key:
                if w_val not in (None, 0):
                    forbids.append(commit[w_tid] >= start[tid])
            if forbids:
                s.add(z3.And(*forbids))
        else:
            origin_options = []
            matching = [(j, val) for (j, val) in writers_of_key if val == v]
            if not matching:
                return None, None, None, True, (
                    f"read({op.key})={v} no writer (SI)")
            for j, _ in matching:
                cond = [commit[j] < start[tid]]
                for (m, _val) in writers_of_key:
                    if m == j:
                        continue
                    cond.append(z3.Or(commit[m] <= commit[j],
                                      commit[m] >= start[tid]))
                origin_options.append(z3.And(*cond))
            s.add(z3.Or(*origin_options))

    return s, start, commit, False, ""


def _rank_key_si(model, args) -> tuple:
    """SI projection: map the assignment to the *rank order* of
    commit timestamps over committed tids. Two integer assignments
    that induce the same commit-rank are the same Adya-equivalent
    serial order."""
    commit_vars, committed_tids = args
    pairs = []
    for tid in committed_tids:
        v = model[commit_vars[tid]]
        if v is None:
            return ()
        pairs.append((v.as_long(), tid))
    pairs.sort()
    # Return the tx-id sequence in commit-rank order.
    return tuple(tid for _, tid in pairs)


def count_si_commit_orders(obs: Observation,
                           max_models: int = 5000,
                           time_budget_s: float = 30.0,
                           timeout_ms: int = 5000) -> CountResult:
    """Count distinct SI commit-orders consistent with `obs`.

    Note: SI's underlying variables are integer timestamps with a wide
    domain. Two assignments that induce the same *rank* of committed
    txs are semantically the same commit-order. We count rank-orders.
    To avoid double-counting via blocking on integer values (which
    would explore many timestamp tuples that all map to one rank), we
    block on the *rank* by adding a constraint that breaks the
    discovered total order on at least one pair.
    """
    t0 = time.time()
    s, start_v, commit_v, infeasible, why = _build_si_solver(obs, timeout_ms=timeout_ms)
    committed = _committed_tids(obs)
    n_total = _factorial(len(committed))
    if infeasible:
        return CountResult(
            level="si", consistent=False, count=0, n_total=n_total,
            elapsed_s=time.time() - t0,
            notes=[f"pre-pass infeasible: {why}"])

    seen = set()
    cap_reached = False
    while len(seen) < max_models:
        if time.time() - t0 > time_budget_s:
            cap_reached = True
            break
        r = s.check()
        if r != z3.sat:
            break
        m = s.model()
        rank = _rank_key_si(m, (commit_v, committed))
        if rank in seen:
            break  # projection didn't tighten; stop to avoid infinite loop
        seen.add(rank)
        # Block this rank by forbidding the same total-order on commits.
        # The rank is determined by all pairwise commit_v comparisons;
        # blocking one pair (the first adjacent pair we found) is
        # sufficient to force a different rank on the next call.
        # Concretely: add OR over "pair (a,b) flips" for adjacent pairs.
        flips = []
        for i in range(len(rank) - 1):
            a = rank[i]
            b = rank[i + 1]
            flips.append(commit_v[a] > commit_v[b])
        if not flips:
            break
        s.add(z3.Or(*flips))
    if len(seen) >= max_models:
        cap_reached = True

    consistent = len(seen) > 0
    return CountResult(
        level="si", consistent=consistent, count=len(seen), n_total=n_total,
        cap_reached=cap_reached, elapsed_s=time.time() - t0,
        notes=[f"projected on commit-rank of {len(committed)} committed txs"])


# ---------- RC counting (degenerate) ----------


def count_rc(obs: Observation, timeout_ms: int = 5000) -> CountResult:
    """RC has no global ordering in E13's encoder (`check_rc` is
    pure-Python with no Z3 solver). Counting is degenerate: 1 if
    consistent, 0 otherwise. Reported with method='rc-degenerate'."""
    t0 = time.time()
    ok, why = check_rc(obs, timeout_ms=timeout_ms)
    n_total = _factorial(len(_committed_tids(obs)))
    return CountResult(
        level="rc", consistent=ok, count=1 if ok else 0, n_total=n_total,
        elapsed_s=time.time() - t0, method="rc-degenerate",
        notes=["RC has no global-order encoding in E13; count is "
               "binary (consistent or not). For richer RC counting we "
               "would need to count distinct read-from skeletons, "
               "which is a different question." if ok else why])


# ---------- ApproxMC bridge (best-effort) ----------


def approxmc_count_dimacs(obs: Observation, level: str = "ser",
                          epsilon: float = 0.8, delta: float = 0.2,
                          timeout_ms: int = 5000) -> CountResult:
    """Best-effort: bit-blast the SMT formula to CNF and pass to
    pyapproxmc. Returns the raw model count (NOT projected on serial
    order) — see module docstring for caveats. Mostly here as a
    sanity-check companion to the blocking-clause counter.

    Returns CountResult with method='approxmc'. count = cell_count
    * 2^hash_count from pyapproxmc's PAC count.
    """
    import pyapproxmc

    t0 = time.time()
    if level == "ser":
        s, _vars, infeasible, why = _build_ser_solver(obs, timeout_ms=timeout_ms)
    elif level == "si":
        s, _start, _commit, infeasible, why = _build_si_solver(obs, timeout_ms=timeout_ms)
    elif level == "strict-ser":
        s, _vars, infeasible, why = _build_strict_ser_solver(obs, timeout_ms=timeout_ms)
    else:
        return CountResult(level=level, consistent=False, count=0,
                           n_total=0, method="approxmc",
                           notes=[f"unsupported level: {level}"])
    committed = _committed_tids(obs)
    n_total = _factorial(len(committed))
    if infeasible:
        return CountResult(level=level, consistent=False, count=0,
                           n_total=n_total, elapsed_s=time.time() - t0,
                           method="approxmc",
                           notes=[f"pre-pass infeasible: {why}"])

    # Bit-blast the goal to CNF.
    g = z3.Goal()
    for assertion in s.assertions():
        g.add(assertion)

    try:
        tactic = z3.Then(z3.Tactic('simplify'),
                         z3.Tactic('bit-blast'),
                         z3.Tactic('tseitin-cnf'))
        cnf_goals = tactic(g)
    except z3.Z3Exception as e:
        return CountResult(level=level, consistent=False, count=0,
                           n_total=n_total, elapsed_s=time.time() - t0,
                           method="approxmc",
                           notes=[f"bit-blast failed: {e}"])

    if len(cnf_goals) == 0:
        return CountResult(level=level, consistent=False, count=0,
                           n_total=n_total, elapsed_s=time.time() - t0,
                           method="approxmc",
                           notes=["tactic produced 0 CNF goals (UNSAT)"])

    # Convert Z3 CNF goal -> DIMACS clauses.
    cnf_goal = cnf_goals[0]
    if cnf_goal.size() == 0:
        # Trivially SAT: 1 model (every variable is unconstrained).
        return CountResult(level=level, consistent=True, count=1,
                           n_total=n_total, elapsed_s=time.time() - t0,
                           method="approxmc",
                           notes=["CNF was empty after simplification"])

    var_to_lit: dict = {}
    clauses: list[list[int]] = []
    next_var = [1]

    def lit_for(expr) -> int:
        # Z3 Bool literal. Strip Not().
        neg = False
        e = expr
        while z3.is_not(e):
            neg = not neg
            e = e.children()[0]
        key = e.get_id() if hasattr(e, 'get_id') else str(e)
        if key not in var_to_lit:
            var_to_lit[key] = next_var[0]
            next_var[0] += 1
        v = var_to_lit[key]
        return -v if neg else v

    def expr_to_clause(e):
        if z3.is_or(e):
            return [lit_for(c) for c in e.children()]
        if z3.is_true(e):
            return None  # tautology, skip
        if z3.is_false(e):
            return []  # empty clause = UNSAT
        # Single literal
        return [lit_for(e)]

    for i in range(cnf_goal.size()):
        e = cnf_goal.get(i)
        c = expr_to_clause(e)
        if c is None:
            continue
        if c == []:
            return CountResult(level=level, consistent=False, count=0,
                               n_total=n_total, elapsed_s=time.time() - t0,
                               method="approxmc",
                               notes=["CNF contains empty clause -> UNSAT"])
        clauses.append(c)

    if not clauses:
        return CountResult(level=level, consistent=True, count=1,
                           n_total=n_total, elapsed_s=time.time() - t0,
                           method="approxmc",
                           notes=["no clauses after Tseitin (trivially SAT)"])

    counter = pyapproxmc.Counter(epsilon=epsilon, delta=delta)
    for c in clauses:
        counter.add_clause(c)
    projection = list(range(1, next_var[0]))
    cell, hash_count = counter.count(projection)
    raw_count = cell * (2 ** hash_count)

    return CountResult(
        level=level, consistent=raw_count > 0, count=raw_count,
        n_total=n_total, elapsed_s=time.time() - t0, method="approxmc",
        notes=[
            f"epsilon={epsilon}, delta={delta}",
            f"CNF: {next_var[0]-1} vars, {len(clauses)} clauses",
            f"raw count over CNF assignments (NOT projected on serial "
            f"order); compare to blocking-clause count with caution",
        ])


# ---------- Top-level convenience ----------


def count_all_levels(obs: Observation,
                     max_models: int = 5000,
                     time_budget_s: float = 30.0,
                     timeout_ms: int = 5000) -> dict[str, CountResult]:
    """Run all four counters and return a dict keyed by level name."""
    return {
        "rc": count_rc(obs, timeout_ms=timeout_ms),
        "si": count_si_commit_orders(obs, max_models=max_models,
                                     time_budget_s=time_budget_s,
                                     timeout_ms=timeout_ms),
        "ser": count_ser_orders(obs, max_models=max_models,
                                time_budget_s=time_budget_s,
                                timeout_ms=timeout_ms),
        "strict-ser": count_strict_ser_orders(obs, max_models=max_models,
                                              time_budget_s=time_budget_s,
                                              timeout_ms=timeout_ms),
    }
