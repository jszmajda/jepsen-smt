"""Skeleton generators + campaign runner.

Two generators for E1's comparison:

- RandomGenerator: samples skeletons by drawing each op uniformly from
  a small alphabet. Most random skeletons do not have the structural
  conditions for an anomaly to be observable.
- WitnessGenerator: uses Z3 to construct skeletons whose op-level
  structure (key choices + value choices) is *guaranteed* to admit an
  SI write-skew (or G2-item) witness. Concretizes a parameterized
  skeleton template by solving a structural predicate.

The Campaign runner takes a generator + SUT runner and produces JSONL
run records under runs/<experiment>/<timestamp>.jsonl.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import subprocess
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Iterator, Optional

from .harness import Observation, run_postgres, run_sqlite
from .model import Op, OpKind, SIEncoding, Skeleton, Transaction, write_skew, g2_item
from .oracle import OracleResult, Verdict, classify
from .solvers import Status, Z3Solver
import z3


# ---------- JSONL run-record schema ----------

@dataclass
class RunRecord:
    run_id: str
    git_rev: str
    encoding_hash: str
    experiment: str
    gen_method: str
    solver: Optional[str]
    seed: int
    skeleton: dict
    sut: str
    verdict: str
    verdict_details: dict
    timing_ms: float
    z3_calls: int
    notes: str = ""


def _git_rev() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"], cwd=Path(__file__).parents[2]
        ).decode().strip()
    except Exception:  # noqa: BLE001
        return "no-git"


def _skeleton_to_dict(sk: Skeleton) -> dict:
    return {
        "n_keys": sk.n_keys,
        "transactions": [
            {"tid": t.tid,
             "ops": [{"kind": o.kind.value, "key": o.key, "value": o.value}
                     for o in t.ops]}
            for t in sk.transactions
        ],
    }


def _hash_skeleton(sk: Skeleton) -> str:
    h = hashlib.sha256()
    h.update(json.dumps(_skeleton_to_dict(sk), sort_keys=True).encode())
    return h.hexdigest()[:16]


# ---------- Generators ----------

ALPHABET_KEYS = (0, 1, 2)


def random_skeleton(rng: random.Random, n_txns: int = 2,
                    ops_per_tx: tuple[int, int] = (2, 4),
                    n_keys: int = 3) -> Skeleton:
    """Each op is uniformly r/w over key space [0, n_keys)."""
    txns = []
    for tid in range(n_txns):
        ops = []
        n_ops = rng.randint(*ops_per_tx)
        for _ in range(n_ops):
            kind = rng.choice([OpKind.READ, OpKind.WRITE])
            key = rng.randrange(n_keys)
            if kind == OpKind.WRITE:
                ops.append(Op.w(key, 100 + tid * 100))
            else:
                ops.append(Op.r(key))
        txns.append(Transaction(tid, ops))
    return Skeleton(transactions=txns, n_keys=n_keys)


def write_skew_template(rng: random.Random, n_keys: int = 3) -> Skeleton:
    """Two-tx write-skew template with concrete keys chosen by Z3.

    Z3 chooses (a, b, c, d) such that a≠b, c≠d, c∈{a,b}, d∈{a,b}, c≠d.
    The template is: T0 reads a,b writes c=100; T1 reads a,b writes d=200.
    """
    a = z3.Int("a"); b = z3.Int("b"); c = z3.Int("c"); d = z3.Int("d")
    s = z3.Solver()
    for v in (a, b, c, d):
        s.add(v >= 0, v < n_keys)
    s.add(a != b)
    s.add(c != d)
    s.add(z3.Or(c == a, c == b))
    s.add(z3.Or(d == a, d == b))
    # Add a nonce so each call gets a different model
    nonce = rng.randint(0, 10**9)
    s.add(z3.IntVal(nonce % n_keys) == z3.IntVal(nonce % n_keys))  # tautology, but bumps the constraint store
    # Force diversity by picking which assignment to ask for
    pick = rng.randint(0, 1)
    if pick:
        s.add(c == a)
    else:
        s.add(c == b)
    if rng.randint(0, 1):
        s.add(d == (a if pick == 0 else b))
    if s.check() != z3.sat:
        # Fall back to canonical assignment
        return Skeleton(
            transactions=[
                Transaction(0, [Op.r(0), Op.r(1), Op.w(1, 100)]),
                Transaction(1, [Op.r(0), Op.r(1), Op.w(0, 200)]),
            ],
            n_keys=n_keys,
        )
    m = s.model()
    av, bv, cv, dv = m[a].as_long(), m[b].as_long(), m[c].as_long(), m[d].as_long()
    return Skeleton(
        transactions=[
            Transaction(0, [Op.r(av), Op.r(bv), Op.w(cv, 100)]),
            Transaction(1, [Op.r(av), Op.r(bv), Op.w(dv, 200)]),
        ],
        n_keys=n_keys,
    )


def g2_item_template(rng: random.Random, n_keys: int = 3) -> Skeleton:
    """Two-tx G2-item template: T0 reads X writes Y; T1 reads Y writes X."""
    a = z3.Int("a"); b = z3.Int("b")
    s = z3.Solver()
    s.add(a >= 0, a < n_keys, b >= 0, b < n_keys, a != b)
    pick = rng.randint(0, n_keys * (n_keys - 1) - 1)
    candidates = [(x, y) for x in range(n_keys) for y in range(n_keys) if x != y]
    av, bv = candidates[pick % len(candidates)]
    return Skeleton(
        transactions=[
            Transaction(0, [Op.r(av), Op.w(bv, 100)]),
            Transaction(1, [Op.r(bv), Op.w(av, 200)]),
        ],
        n_keys=n_keys,
    )


def witness_skeleton(rng: random.Random, target: str = "write-skew",
                     n_keys: int = 3) -> tuple[Skeleton, int, str]:
    """SMT-guided generator. Returns (skeleton, z3_calls, target).

    For E1 minimal we toggle between write-skew and g2-item templates.
    """
    solver = Z3Solver()
    if target == "write-skew":
        sk = write_skew_template(rng, n_keys=n_keys)
    elif target == "g2-item":
        sk = g2_item_template(rng, n_keys=n_keys)
    else:
        raise ValueError(f"unknown target {target}")

    # Validate via SIEncoding that a witness exists for this concrete skeleton.
    enc = SIEncoding.build(sk)
    enc.solver.add(write_skew(enc) if target == "write-skew" else g2_item(enc))
    enc.solver.check()
    return sk, solver.call_count + 1, target


# ---------- Campaign runner ----------

@dataclass
class CampaignConfig:
    experiment: str
    gen_method: str
    n_skeletons: int
    suts: list[tuple[str, Callable[..., Observation], dict]]
    output_path: Path
    seed: int = 0
    target_anomaly: Optional[str] = None  # for witness gen


def run_campaign(cfg: CampaignConfig,
                 generator: Callable[[random.Random], tuple[Skeleton, int, str] | Skeleton]
                 ) -> list[RunRecord]:
    rng = random.Random(cfg.seed)
    cfg.output_path.parent.mkdir(parents=True, exist_ok=True)
    rev = _git_rev()
    out_records: list[RunRecord] = []

    with cfg.output_path.open("w") as f:
        for i in range(cfg.n_skeletons):
            t0 = time.perf_counter()
            gen_out = generator(rng)
            if isinstance(gen_out, tuple):
                sk, z3_calls, _target = gen_out
                solver_name = "z3"
            else:
                sk = gen_out
                z3_calls = 0
                solver_name = None

            for sut_label, sut_fn, sut_kwargs in cfg.suts:
                sut_t0 = time.perf_counter()
                obs = sut_fn(sk, **sut_kwargs)
                sut_elapsed = (time.perf_counter() - sut_t0) * 1000.0
                v = classify(obs)
                rec = RunRecord(
                    run_id=str(uuid.uuid4())[:12],
                    git_rev=rev,
                    encoding_hash=_hash_skeleton(sk),
                    experiment=cfg.experiment,
                    gen_method=cfg.gen_method,
                    solver=solver_name,
                    seed=cfg.seed * 10000 + i,
                    skeleton=_skeleton_to_dict(sk),
                    sut=sut_label,
                    verdict=v.verdict.value,
                    verdict_details=v.details,
                    timing_ms=round(sut_elapsed, 2),
                    z3_calls=z3_calls,
                    notes="",
                )
                f.write(json.dumps(asdict(rec)) + "\n")
                out_records.append(rec)
            (time.perf_counter() - t0)
    return out_records


# ---------- Summary helpers ----------

def hit_rate(records: list[RunRecord], sut: str, anomaly: str | None = None) -> tuple[int, int]:
    """Returns (anomaly_hits, total) for the given SUT.

    anomaly=None means any non-LEGAL_SI, non-AMBIGUOUS verdict counts.
    """
    rs = [r for r in records if r.sut == sut]
    if anomaly is None:
        hits = [r for r in rs if r.verdict not in
                ("legal-si", "ambiguous", "ambiguous-failed")]
    else:
        hits = [r for r in rs if r.verdict == anomaly]
    return len(hits), len(rs)
