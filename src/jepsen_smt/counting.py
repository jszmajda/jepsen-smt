"""Model counting (#SMT) over E13's isolation-consistency encodings.

Given an Observation, we build a SAT formula that captures the same
PG-row-state semantics as `check_si` / `check_ser`, then count the
number of distinct *serial orders* (or *commit-rank orders*)
consistent with the observation.

What we measure (read this first — the projection is load-bearing):
================================================================

A history that's "SER-consistent" admits some number of distinct
serial orders that explain it. We count those orders. But there is no
canonical "the count" — *what we count is a function of which
projection we apply to the underlying SMT model space*. Round 1
red-team review (`RED_TEAM_H16_COUNTING.md`, Mutation 2) demonstrated
this concretely: swapping SI's projection from rank-of-commit to
joint event-rank of starts+commits changed headline numbers from
24→108 on INSERT-DELETE-INSERT-NULL (under fully-blocking event-rank
enumeration; the original R1 number `73` was a partial enumeration
artifact and is not reproducible — see RED_TEAM_H16_COUNTING_R2.md
Mutation F), 3→9 on S2-shape DELETE, and 2→6 on read-only predicates.
**The choice of projection is not a "design call" — it is a
definition of what one is measuring.**

The projections this module commits to:

- **SER / strict-SER**: project on the integer values of `pos[]` over
  *committed* transactions only (the permutation of committed-tx
  positions). Two SMT models with the same committed `pos[]`
  permutation are the same SER serial order. Aborted txs are not
  enumerated — they don't have a serial position.
  Justification: Adya's serializability is defined as the existence
  of a total order over committed transactions; the natural counting
  unit is "how many such total orders explain the observation".
- **SI**: project on the *rank order* of `commit[]` integer
  timestamps over committed transactions. Two SMT models with the
  same commit-rank are the same SI commit order. Justification: Adya
  PL-SI is defined relative to commit-time totality; snapshot-time
  freedom is intentional and the count over commit-rank is the
  cleanest equivalent of the SER unit.

**Other reasonable projections give different numbers.** Examples
that have been tested and produce different numbers:

- joint event-rank of (start[], commit[]) interleaved as a 2N-element
  permutation: distinguishes more SMT models than rank-of-commit
  alone, gives larger headline counts at SI. Re-derived in
  RED_TEAM_H16_COUNTING_R2.md Mutation F: 6 on read-only predicates,
  9 on S2-shape DELETE pred=all, **108** (not the R1 paragraph's
  reported `73`) on INSERT-DELETE-INSERT-NULL.
- projection that includes aborted-tx positions: meaningless inflation;
  the prior version of this module did this and got count=2 instead
  of the correct count=1 on `aborted predicate reader`. Per R2
  Mutation E. Fixed: pos[] is now over committed txs only.

The "n_total = N!" denominator only fits the rank/permutation
projections committed to here. **Comparing SI counts to SER counts
is fair only insofar as both are projected onto similarly-shaped
spaces** (rank of N committed txs in both); the denominators agree
but the *spaces being ranked* are different (commit-time integers vs
permutation positions). Cross-level count comparisons are best read
qualitatively (does L1 admit strictly more orderings than L2?) not
quantitatively (the literal ratio is in different "currencies").

Counting paths exposed:

- `count_ser_orders` / `count_si_commit_orders` /
  `count_strict_ser_orders`: exact counting via Z3 blocking-clause
  enumeration. Bounded by `max_models` to keep the loop terminating;
  if the cap is hit, we report `cap_reached=True` and the count is a
  lower bound.
- `count_rc`: degenerate under the current encoder — `check_rc` is
  pure-Python (no Z3 solver), so there's no formula to count. We
  return 1 (consistent) or 0 (not).

(There used to be an ApproxMC bridge; R1 review found it returns
`count=1` on UNSAT formulas, off by 120x on N=5 free-permutation
cases, and ~14x off on IDIN SI. It's been removed — the projection
into CNF was over Tseitin auxiliaries, not the input variables that
encode serial-order choices, so the numbers had no useful semantics.)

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
    _own_preceding_is_pure_write,
    _own_preceding_write,
    _own_preceding_write_conditional,
    _tx_effective_state,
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
    method: str = "blocking-clause"  # "blocking-clause" | "rc-degenerate"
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


def _insert_effective_set(sk, obs: Observation, key: int,
                          exclude_tid: int) -> set[int]:
    """Set of committed tx ids whose effective contribution to `key`
    brings the row to a *present* state via INSERT.

    A pure WRITE on an initially-populated key is NOT insert-effective:
    PG row-state semantics make it a no-op on absent rows, so the
    writer doesn't bring the row back if a DELETE precedes it in
    serial order.

    A tx with `[insert(k, v), delete(k)]` has effective DELETE_SENTINEL
    and is therefore NOT in this set (it ends in absent).
    A tx with `[delete(k), insert(k, v)]` ends present at v and IS
    in this set.

    The encoder uses this to differentiate writers whose serial
    placement matters for absence/presence (insert-effective and
    delete-effective) from writers whose serial placement is invisible
    to a NULL/absent reader because their WRITE was a no-op (pure-WRITE
    on absent row). Per RED_TEAM_H16_COUNTING_R2.md Mutation E.
    """
    out: set[int] = set()
    for tid in range(sk.n_txns):
        if tid == exclude_tid or obs.aborted.get(tid, False):
            continue
        if not any(op.kind == OpKind.INSERT and op.key == key
                   for op in sk.transactions[tid].ops):
            continue
        eff = _tx_effective_state(sk, tid, key)
        if eff is not None and eff != DELETE_SENTINEL:
            out.add(tid)
    return out


# ---------- Constraint rebuilders ----------
#
# These functions REBUILD the constraint set that check_ser / check_si
# emit, but return a (Solver, projection_vars) pair so we can count
# rather than just decide. We deliberately mirror inference.py's logic
# rather than refactoring inference.py — the counter is purely a
# read-side helper that should not perturb the oracle. Drift between
# this file and inference.py is a documented risk; see H16_COUNTING_DEMO.md.


def _build_ser_solver(obs: Observation, timeout_ms: int = 5000):
    """Build SER constraint set with PG row-state semantics (point
    reads + predicate reads). Returns (solver, pos_vars, infeasible_pre,
    why) where infeasible_pre is True iff the encoder-level pre-pass
    already returned False (no legal model exists).

    PG row-state semantics (per RED_TEAM_E13_ROUND6 finding 2 and
    RED_TEAM_H16_COUNTING_R2 Mutation E):
      - WRITE on absent row is a no-op (cross-tx as well as intra-tx).
      - INSERT-effective writers (those with an INSERT op whose final
        effective state is non-DELETE) bring an absent row to present.
      - DELETE-effective writers (those whose final effective state is
        DELETE_SENTINEL) make a present row absent.
      - Pure WRITE-effective writers (no INSERT op, effective value
        non-DELETE) only modify the row if the row is present at
        their pos[]; otherwise they are no-ops.

    The encoding for absent / matching / non-matching reads needs to
    differentiate INSERT-effective vs pure-WRITE-effective writers when
    enforcing window constraints around DELETE / latest-writer options,
    or it overcounts (matching: pure-WRITE invalid serial orders
    admitted as valid) and undercounts (NULL-read: valid orders with
    pure-WRITE in [delete, reader] window rejected).

    pos[] is allocated only over committed tids; aborted txs get a
    constant placeholder (irrelevant — no constraint references them).
    """
    sk = obs.skeleton
    N = sk.n_txns

    ok, why = _validate_no_sentinel_leak(obs)
    if not ok:
        return None, None, True, why

    s = z3.Solver()
    s.set("timeout", timeout_ms)
    committed = _committed_tids(obs)
    n_committed = len(committed)
    pos: list = [None] * N
    for i, tid in enumerate(committed):
        pos[tid] = z3.Int(f"pos_{tid}")
        s.add(pos[tid] >= 0, pos[tid] < n_committed)
    # Aborted txs: assign a constant out-of-range position so any
    # accidental reference resolves to a stable value distinct from
    # all committed positions. Constraints never reference these.
    for tid in range(N):
        if pos[tid] is None:
            pos[tid] = z3.IntVal(-1 - tid)
    if n_committed > 0:
        s.add(z3.Distinct(*[pos[tid] for tid in committed]))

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
            insert_eff = _insert_effective_set(sk, obs, op.key, tid)
            options = []
            if not _is_initially_populated(sk, op.key):
                # Unborn-key option: no INSERT-effective writer commits
                # before reader. Pure-WRITEs and DELETEs irrelevant
                # (no row to modify until INSERT).
                cond = [pos[ins] >= pos[tid] for ins in insert_eff]
                options.append(z3.And(*cond) if cond else z3.BoolVal(True))
            for (w_tid, w_val) in writers_of_key:
                if w_val != DELETE_SENTINEL:
                    continue
                # DELETE option: w_tid is a DELETE-effective writer that
                # commits before reader, AND no INSERT-effective writer
                # is between (w_tid, reader). Pure-WRITE writers in the
                # window are no-ops (row absent after w_tid's DELETE).
                cond = [pos[w_tid] < pos[tid]]
                for m in insert_eff:
                    if m == w_tid:
                        continue
                    cond.append(z3.Or(pos[m] <= pos[w_tid],
                                      pos[m] >= pos[tid]))
                options.append(z3.And(*cond))
            if not options:
                return None, None, True, (
                    f"read({op.key})=NULL by tx {tid} op {op_idx}: "
                    f"key initially populated, no DELETE")
            s.add(z3.Or(*options))
            continue
        if own_v is not None:
            if own_v == v:
                # Per RED_TEAM_H18_FIX.md finding 3 (extended): pure-
                # WRITE on initially-populated key is no-op'd by any
                # cross-tx DELETE-effective writer preceding reader.
                if (own_v != DELETE_SENTINEL
                        and _is_initially_populated(sk, op.key)
                        and _own_preceding_is_pure_write(sk, tid, op_idx, op.key)):
                    writers_of_key = list(_writers_of_key(sk, obs, op.key, tid))
                    for (w_tid, w_val) in writers_of_key:
                        if w_val == DELETE_SENTINEL:
                            s.add(pos[w_tid] >= pos[tid])
                continue
            s.add(z3.BoolVal(False))
            continue
        # Reader-side RYOW gap (per RED_TEAM_H18_FIX.md finding 3).
        own_v_cond = _own_preceding_write_conditional(sk, tid, op_idx, op.key)
        if own_v_cond is not None:
            if own_v_cond != v:
                s.add(z3.BoolVal(False))
                continue
            ie = _insert_effective_set(sk, obs, op.key, tid)
            if not ie:
                s.add(z3.BoolVal(False))
                continue
            writers_of_key = list(_writers_of_key(sk, obs, op.key, tid))
            delete_eff = [m for (m, val) in writers_of_key
                          if val == DELETE_SENTINEL]
            insert_options = []
            for i in ie:
                sub = [pos[i] < pos[tid]]
                for m in delete_eff:
                    if m == i:
                        continue
                    sub.append(z3.Or(pos[m] <= pos[i],
                                     pos[m] >= pos[tid]))
                insert_options.append(z3.And(*sub))
            s.add(z3.Or(*insert_options))
            continue
        writers_of_key = list(_writers_of_key(sk, obs, op.key, tid))
        insert_eff = _insert_effective_set(sk, obs, op.key, tid)
        initially_pop = _is_initially_populated(sk, op.key)
        if v == 0 and initially_pop:
            # v=0 on initially-populated key: requires that NO
            # state-changing event has produced a non-zero state
            # before reader. State-changers: DELETE-effective and
            # INSERT-effective writers (must be ≥ reader). Non-zero
            # pure-WRITE writers must also be ≥ reader (they would
            # set v to non-zero on a present row). Note: a DELETE
            # before reader leaves row absent, NOT v=0; so DELETEs
            # must be ≥ reader too.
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
                # j wrote effective value v. For j's value to be visible
                # at reader: pos[j] < pos[reader]. No other writer in
                # (j, reader) window may change state to a different
                # value (INSERT-effective changes to its insert value;
                # DELETE makes absent; pure-WRITE writes its value).
                # Additionally, if j is non-INSERT-effective AND the
                # key is initially populated, then j's WRITE landed on
                # present — so no DELETE may sit BEFORE j (else j is
                # no-op and can't produce v). And if j is non-INSERT
                # AND key is initially-non-populated, j requires some
                # INSERT-effective writer to precede (H18 / Bug B).
                cond = [pos[j] < pos[tid]]
                j_is_insert_eff = j in insert_eff
                if not j_is_insert_eff and not initially_pop:
                    # H18: j is pure-WRITE on insertable key. Need
                    # some INSERT-effective writer i to precede j AND
                    # no DELETE-effective writer in (i, j).
                    delete_eff_tids = [m for (m, m_val) in writers_of_key
                                       if m_val == DELETE_SENTINEL]
                    insert_options = []
                    for i in insert_eff:
                        if i == j:
                            continue
                        sub = [pos[i] < pos[j]]
                        for m in delete_eff_tids:
                            if m == i or m == j:
                                continue
                            sub.append(z3.Or(pos[m] <= pos[i],
                                             pos[m] >= pos[j]))
                        insert_options.append(z3.And(*sub))
                    if not insert_options:
                        # No INSERT-effective writer; pure-WRITE never
                        # takes effect on insertable key.
                        continue
                    cond.append(z3.Or(*insert_options))
                for (m, m_val) in writers_of_key:
                    if m == j:
                        continue
                    if m_val == DELETE_SENTINEL:
                        if not j_is_insert_eff and initially_pop:
                            # m must be after reader: a DELETE before
                            # reader would either pre-empt j (no-op)
                            # or leave absent at reader.
                            cond.append(pos[m] >= pos[tid])
                        else:
                            # j brings the row back via INSERT, so a
                            # DELETE m can be before j (j re-inserts).
                            # m just can't be in (j, reader).
                            cond.append(z3.Or(pos[m] <= pos[j],
                                              pos[m] >= pos[tid]))
                    else:
                        # Non-DELETE m (INSERT-effective or pure-WRITE):
                        # m in (j, reader) would change state.
                        cond.append(z3.Or(pos[m] <= pos[j],
                                          pos[m] >= pos[tid]))
                options.append(z3.And(*cond))
            if not options:
                return None, None, True, (
                    f"read({op.key})={v}: no model under PG row-state semantics")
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
            insert_eff_k = _insert_effective_set(sk, obs, k, tid)
            initially_pop_k = _is_initially_populated(sk, k)
            if k in observed_by_key:
                v_obs = observed_by_key[k]
                if not predicate_matches(op.predicate, k, v_obs):
                    return None, None, True, (
                        f"predicate row ({k},{v_obs}) malformed (SER)")
                if v_obs == 0 and initially_pop_k:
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
                        w_is_insert_eff = w in insert_eff_k
                        cond = [pos[w] < pos[tid]]
                        if not w_is_insert_eff and not initially_pop_k:
                            # H18: pure-WRITE on insertable. Need some
                            # INSERT-effective i to precede w.
                            delete_eff_tids = [m for (m, m_val) in writers
                                               if m_val == DELETE_SENTINEL]
                            insert_options = []
                            for i in insert_eff_k:
                                if i == w:
                                    continue
                                sub = [pos[i] < pos[w]]
                                for m in delete_eff_tids:
                                    if m == i or m == w:
                                        continue
                                    sub.append(z3.Or(pos[m] <= pos[i],
                                                     pos[m] >= pos[w]))
                                insert_options.append(z3.And(*sub))
                            if not insert_options:
                                continue
                            cond.append(z3.Or(*insert_options))
                        for (m, m_val) in writers:
                            if m == w:
                                continue
                            if m_val == DELETE_SENTINEL:
                                if not w_is_insert_eff and initially_pop_k:
                                    cond.append(pos[m] >= pos[tid])
                                else:
                                    cond.append(z3.Or(pos[m] <= pos[w],
                                                      pos[m] >= pos[tid]))
                            else:
                                cond.append(z3.Or(pos[m] <= pos[w],
                                                  pos[m] >= pos[tid]))
                        options.append(z3.And(*cond))
                    if not options:
                        return None, None, True, (
                            f"predicate key {k}={v_obs}: no model "
                            f"under PG row-state semantics")
                    s.add(z3.Or(*options))
            else:
                # k not in result → "no matching value at reader". Can be:
                #  (a) no INSERT-effective writer of a matching value
                #      committed before reader (initially-non-pop) AND no
                #      pure-WRITE writer of matching value succeeded;
                #  (b) initial v=0 doesn't match;
                #  (c) latest state-change before reader is DELETE or a
                #      writer of a non-matching value, and any later
                #      no-op pure-WRITEs of matching value don't matter.
                non_matching_options = []
                if not initially_pop_k:
                    # Unborn for reader: no INSERT-effective before reader.
                    cond = [pos[ins] >= pos[tid] for ins in insert_eff_k]
                    non_matching_options.append(
                        z3.And(*cond) if cond else z3.BoolVal(True))
                if initially_pop_k \
                        and not predicate_matches(op.predicate, k, 0):
                    # Initial state matches → row not in result. Need
                    # all state-change events ≥ reader. State-change =
                    # DELETE or any non-zero writer (pure-WRITE or
                    # INSERT-effective).
                    cond = [pos[w] >= pos[tid] for (w, val) in writers
                            if val not in (None, 0)]
                    non_matching_options.append(
                        z3.And(*cond) if cond else z3.BoolVal(True))
                # Latest state-change before reader is non-matching:
                # either a DELETE (absent → not in result) or a
                # non-matching-value writer (effective only if
                # row-present-at-w).
                for (w, val) in writers:
                    if val is None or val == 0:
                        continue
                    is_delete = (val == DELETE_SENTINEL)
                    if not is_delete and predicate_matches(op.predicate, k, val):
                        continue
                    cond = [pos[w] < pos[tid]]
                    if is_delete:
                        for m in insert_eff_k:
                            if m == w:
                                continue
                            cond.append(z3.Or(pos[m] <= pos[w],
                                              pos[m] >= pos[tid]))
                    else:
                        # Non-matching pure-WRITE or INSERT-effective.
                        w_is_insert_eff = w in insert_eff_k
                        if not w_is_insert_eff and not initially_pop_k:
                            # H18: pure-WRITE on insertable. WRITE only
                            # takes effect under cross-tx INSERT-first.
                            delete_eff_tids = [m for (m, m_val) in writers
                                               if m_val == DELETE_SENTINEL]
                            insert_options = []
                            for i in insert_eff_k:
                                if i == w:
                                    continue
                                sub = [pos[i] < pos[w]]
                                for m in delete_eff_tids:
                                    if m == i or m == w:
                                        continue
                                    sub.append(z3.Or(pos[m] <= pos[i],
                                                     pos[m] >= pos[w]))
                                insert_options.append(z3.And(*sub))
                            if not insert_options:
                                continue
                            cond.append(z3.Or(*insert_options))
                        for (m, m_val) in writers:
                            if m == w:
                                continue
                            if m_val == DELETE_SENTINEL:
                                if not w_is_insert_eff and initially_pop_k:
                                    cond.append(pos[m] >= pos[tid])
                                else:
                                    cond.append(z3.Or(pos[m] <= pos[w],
                                                      pos[m] >= pos[tid]))
                            else:
                                cond.append(z3.Or(pos[m] <= pos[w],
                                                  pos[m] >= pos[tid]))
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
    permutation of *committed-tx* positions). Aborted txs do not
    receive a serial position and are excluded from the projection,
    consistent with `n_total = (n_committed)!`."""
    out = []
    for v in pos_vars:
        if v is None:
            continue
        val = model[v]
        if val is None:
            out.append(-1)
        else:
            out.append(val.as_long())
    return tuple(out)


def _committed_pos_vars(pos, committed: list[int]) -> list:
    """Extract the Int pos vars for committed tids (drop the placeholder
    constants for aborted tids)."""
    return [pos[tid] for tid in committed]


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
    proj_vars = _committed_pos_vars(pos, committed)
    count, cap, _ = _enumerate_count(
        s, proj_vars, _position_key_ser,
        max_models=max_models, time_budget_s=time_budget_s)
    consistent = count > 0
    return CountResult(
        level="ser", consistent=consistent, count=count, n_total=n_total,
        cap_reached=cap, elapsed_s=time.time() - t0,
        notes=[f"projected on pos_vars (permutation of {len(committed)} "
               f"committed txs)"])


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
    proj_vars = _committed_pos_vars(pos, committed)
    count, cap, _ = _enumerate_count(
        s, proj_vars, _position_key_ser,
        max_models=max_models, time_budget_s=time_budget_s)
    consistent = count > 0
    notes = [f"projected on pos_vars (strict-SER permutation of "
             f"{len(committed)} committed txs)"]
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

    # Predicate-read constraints (mirrors check_si, with PG row-state
    # corrections per RED_TEAM_H16_COUNTING_R2 Mutation E).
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
            insert_eff_k = _insert_effective_set(sk, obs, k, tid)
            initially_pop_k = _is_initially_populated(sk, k)
            if k in observed_by_key:
                v_obs = observed_by_key[k]
                if not predicate_matches(op.predicate, k, v_obs):
                    return None, None, None, True, (
                        f"predicate row ({k},{v_obs}) malformed (SI)")
                if v_obs == 0 and initially_pop_k:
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
                        j_is_insert_eff = j in insert_eff_k
                        if not j_is_insert_eff and not initially_pop_k:
                            continue
                        cond = [commit[j] < start[tid]]
                        for (m, m_val) in writers:
                            if m == j:
                                continue
                            if m_val == DELETE_SENTINEL:
                                if not j_is_insert_eff and initially_pop_k:
                                    cond.append(commit[m] >= start[tid])
                                else:
                                    cond.append(z3.Or(commit[m] <= commit[j],
                                                      commit[m] >= start[tid]))
                            else:
                                cond.append(z3.Or(commit[m] <= commit[j],
                                                  commit[m] >= start[tid]))
                        options.append(z3.And(*cond))
                    if not options:
                        return None, None, None, True, (
                            f"predicate key {k}={v_obs}: no model (SI)")
                    s.add(z3.Or(*options))
            else:
                non_matching_options = []
                if not initially_pop_k:
                    cond = [commit[ins] >= start[tid] for ins in insert_eff_k]
                    non_matching_options.append(
                        z3.And(*cond) if cond else z3.BoolVal(True))
                if initially_pop_k \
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
                    if is_delete:
                        for m in insert_eff_k:
                            if m == w_tid:
                                continue
                            cond.append(z3.Or(commit[m] <= commit[w_tid],
                                              commit[m] >= start[tid]))
                    else:
                        w_is_insert_eff = w_tid in insert_eff_k
                        if not w_is_insert_eff and not initially_pop_k:
                            continue
                        for (m, m_val) in writers:
                            if m == w_tid:
                                continue
                            if m_val == DELETE_SENTINEL:
                                if not w_is_insert_eff and initially_pop_k:
                                    cond.append(commit[m] >= start[tid])
                                else:
                                    cond.append(z3.Or(commit[m] <= commit[w_tid],
                                                      commit[m] >= start[tid]))
                            else:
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
            insert_eff = _insert_effective_set(sk, obs, op.key, tid)
            options = []
            if not _is_initially_populated(sk, op.key):
                cond = [commit[ins] >= start[tid] for ins in insert_eff]
                options.append(z3.And(*cond) if cond else z3.BoolVal(True))
            for (w_tid, w_val) in writers_of_key:
                if w_val != DELETE_SENTINEL:
                    continue
                cond = [commit[w_tid] < start[tid]]
                for m in insert_eff:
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
                # Per RED_TEAM_H18_FIX.md finding 3 (extended).
                if (own_v != DELETE_SENTINEL
                        and _is_initially_populated(sk, op.key)
                        and _own_preceding_is_pure_write(sk, tid, op_idx, op.key)):
                    writers_of_key = list(_writers_of_key(sk, obs, op.key, tid))
                    for (w_tid, w_val) in writers_of_key:
                        if w_val == DELETE_SENTINEL:
                            s.add(commit[w_tid] >= start[tid])
                continue
            s.add(z3.BoolVal(False))
            continue
        # Reader-side RYOW gap (per RED_TEAM_H18_FIX.md finding 3).
        own_v_cond = _own_preceding_write_conditional(sk, tid, op_idx, op.key)
        if own_v_cond is not None:
            if own_v_cond != v:
                s.add(z3.BoolVal(False))
                continue
            ie = _insert_effective_set(sk, obs, op.key, tid)
            if not ie:
                s.add(z3.BoolVal(False))
                continue
            writers_of_key = list(_writers_of_key(sk, obs, op.key, tid))
            delete_eff = [m for (m, val) in writers_of_key
                          if val == DELETE_SENTINEL]
            insert_options = []
            for i in ie:
                sub = [commit[i] < start[tid]]
                for m in delete_eff:
                    if m == i:
                        continue
                    sub.append(z3.Or(commit[m] <= commit[i],
                                     commit[m] >= start[tid]))
                insert_options.append(z3.And(*sub))
            s.add(z3.Or(*insert_options))
            continue
        writers_of_key = list(_writers_of_key(sk, obs, op.key, tid))
        insert_eff = _insert_effective_set(sk, obs, op.key, tid)
        initially_pop = _is_initially_populated(sk, op.key)
        if v == 0 and initially_pop:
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
                j_is_insert_eff = j in insert_eff
                if not j_is_insert_eff and not initially_pop:
                    continue
                cond = [commit[j] < start[tid]]
                for (m, m_val) in writers_of_key:
                    if m == j:
                        continue
                    if m_val == DELETE_SENTINEL:
                        if not j_is_insert_eff and initially_pop:
                            cond.append(commit[m] >= start[tid])
                        else:
                            cond.append(z3.Or(commit[m] <= commit[j],
                                              commit[m] >= start[tid]))
                    else:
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
