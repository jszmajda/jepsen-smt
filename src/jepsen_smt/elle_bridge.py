"""Python wrapper around the Clojure Elle bridge.

Takes a Skeleton + Observation, synthesizes the JSON history format
the bridge expects, runs the bridge as a subprocess, parses the JSON
result. Used as the ground-truth oracle for E13's probe.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .harness import Observation
from .model import OpKind, Skeleton


BRIDGE_DIR = Path(__file__).parents[2] / "scripts" / "elle_bridge"
BREW_OPENJDK = Path("/opt/homebrew/opt/openjdk")


@dataclass
class ElleVerdict:
    strongest_consistency: Optional[str]
    per_model: dict[str, bool]
    anomaly_types: list[str]


def observation_to_history_json(obs: Observation) -> dict:
    """Convert a Skeleton + Observation to the JSON shape the bridge
    expects: {transactions: [{tid, aborted, ops: [{kind, key, value, observed}]}]}.
    """
    sk = obs.skeleton
    txns_json = []
    for tid, txn in enumerate(sk.transactions):
        ops_json = []
        for j, op in enumerate(txn.ops):
            entry = {
                "kind": op.kind.value,
                "key": op.key,
                "value": op.value,
                "observed": obs.reads.get((tid, j)),
            }
            ops_json.append(entry)
        txns_json.append({
            "tid": tid,
            "aborted": bool(obs.aborted.get(tid, False)),
            "ops": ops_json,
        })
    return {"transactions": txns_json}


def _env_with_brew_openjdk() -> dict:
    env = os.environ.copy()
    env["JAVA_HOME"] = str(BREW_OPENJDK)
    env["PATH"] = f"{BREW_OPENJDK}/bin:{env.get('PATH', '')}"
    return env


def classify(obs: Observation, timeout_s: float = 60.0) -> ElleVerdict:
    """Run the Elle bridge on a single Observation; return a parsed verdict."""
    history_json = observation_to_history_json(obs)
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
        json.dump(history_json, f)
        path = f.name
    try:
        proc = subprocess.run(
            ["lein", "run", path],
            cwd=str(BRIDGE_DIR),
            env=_env_with_brew_openjdk(),
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
    finally:
        Path(path).unlink(missing_ok=True)

    if proc.returncode != 0:
        raise RuntimeError(
            f"Elle bridge failed (rc={proc.returncode}):\n"
            f"stdout: {proc.stdout[:500]}\nstderr: {proc.stderr[:500]}"
        )

    # The bridge prints the JSON result on its last stdout line.
    last_line = proc.stdout.strip().split("\n")[-1]
    try:
        result = json.loads(last_line)
    except json.JSONDecodeError as e:
        raise RuntimeError(
            f"Elle bridge returned non-JSON last line:\n{last_line[:500]}\n{e}"
        ) from e

    per_model = {
        entry["model"].lstrip(":"): bool(entry["valid"])
        for entry in result.get("per-model", [])
    }
    return ElleVerdict(
        strongest_consistency=(
            result.get("strongest-consistency", "").lstrip(":") or None
        ),
        per_model=per_model,
        anomaly_types=[a.lstrip(":") for a in result.get("anomaly-types", [])],
    )
