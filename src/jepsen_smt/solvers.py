"""Thin Z3 wrapper used by E1, E5, E9.

Tracks call count and elapsed time per Solver instance (per the
diagnostic-secondary-metric decision in PLAN.md). Z3 is the primary
backend; cvc5 / Yices2 dispatch via SMT-LIB is an E2 concern and not
implemented here.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

import z3


class Status(Enum):
    SAT = "sat"
    UNSAT = "unsat"
    UNKNOWN = "unknown"


@dataclass
class SolveResult:
    status: Status
    model: dict[str, Any] = field(default_factory=dict)
    elapsed_ms: float = 0.0


def _z3_value(v):
    if z3.is_int_value(v):
        return v.as_long()
    if z3.is_true(v):
        return True
    if z3.is_false(v):
        return False
    return str(v)


class Z3Solver:
    """Z3 wrapper with normalized status, timeout, and call counting."""

    def __init__(self, timeout_ms: int = 5000):
        self.timeout_ms = timeout_ms
        self.solver = z3.Solver()
        self.solver.set("timeout", timeout_ms)
        self.call_count = 0
        self.total_elapsed_ms = 0.0

    def add(self, *constraints):
        self.solver.add(*constraints)

    def push(self):
        self.solver.push()

    def pop(self):
        self.solver.pop()

    def check(self) -> SolveResult:
        self.call_count += 1
        t0 = time.perf_counter()
        r = self.solver.check()
        elapsed = (time.perf_counter() - t0) * 1000.0
        self.total_elapsed_ms += elapsed

        if r == z3.sat:
            m = self.solver.model()
            model = {str(d): _z3_value(m[d]) for d in m.decls()}
            return SolveResult(Status.SAT, model, elapsed)
        if r == z3.unsat:
            return SolveResult(Status.UNSAT, {}, elapsed)
        return SolveResult(Status.UNKNOWN, {}, elapsed)

    def stats(self) -> dict[str, Any]:
        return {
            "call_count": self.call_count,
            "total_elapsed_ms": round(self.total_elapsed_ms, 2),
            "timeout_ms": self.timeout_ms,
        }
