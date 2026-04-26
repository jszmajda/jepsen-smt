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
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .harness import Observation
from .model import OpKind, Skeleton


BRIDGE_DIR = Path(__file__).parents[2] / "scripts" / "elle_bridge"
BRIDGE_JAR = BRIDGE_DIR / "target" / "elle-bridge.jar"
BREW_OPENJDK = Path("/opt/homebrew/opt/openjdk")
JAVA_BIN = BREW_OPENJDK / "bin" / "java"


@dataclass
class ElleVerdict:
    strongest_consistency: Optional[str]
    per_model: dict[str, bool]
    anomaly_types: list[str]
    # closed-predicate verdict, if the input was translatable to its
    # restricted predicate language. None when not supported.
    closed_predicate_supported: bool = False
    closed_predicate_strongest: Optional[str] = None
    closed_predicate_per_model: dict[str, bool] = field(default_factory=dict)
    closed_predicate_anomaly_types: list[str] = field(default_factory=list)
    closed_predicate_unsupported_reason: Optional[str] = None


def observation_to_history_json(obs: Observation) -> dict:
    """Convert a Skeleton + Observation to the JSON shape the bridge
    expects.

    Per-tx fields: tid, aborted, start_ns, commit_ns, ops.
    Per-op fields: kind, key, value, observed, predicate (if pr).
    Top-level: predicate_reads — a flat {f"{tid}/{op_idx}": [(k, v), ...]}
    so the closed-predicate path can locate result sets by op location.
    """
    sk = obs.skeleton
    txns_json = []
    pr_results: dict[str, list] = {}
    for tid, txn in enumerate(sk.transactions):
        ops_json = []
        for j, op in enumerate(txn.ops):
            entry = {
                "kind": op.kind.value,
                "key": op.key,
                "value": op.value,
                "observed": obs.reads.get((tid, j)),
            }
            if op.predicate is not None:
                # Predicate is a tuple; serialize as list for JSON.
                entry["predicate"] = list(op.predicate)
            ops_json.append(entry)
            if (tid, j) in obs.predicate_reads:
                pr_results[f"{tid}/{j}"] = [
                    list(row) for row in obs.predicate_reads[(tid, j)]
                ]
        txns_json.append({
            "tid": tid,
            "aborted": bool(obs.aborted.get(tid, False)),
            "start_ns": obs.start_ns.get(tid),
            "commit_ns": obs.commit_ns.get(tid),
            "ops": ops_json,
        })
    return {"transactions": txns_json, "predicate_reads": pr_results}


def _env_with_brew_openjdk() -> dict:
    env = os.environ.copy()
    env["JAVA_HOME"] = str(BREW_OPENJDK)
    env["PATH"] = f"{BREW_OPENJDK}/bin:{env.get('PATH', '')}"
    return env


def _run_bridge(input_obj: dict, timeout_s: float) -> dict | list:
    """Run the Elle bridge uberjar with a JSON input; return parsed JSON output.

    JVM startup dominates per-call cost (~50s cold), so prefer
    classify_batch when classifying multiple histories.
    """
    if not BRIDGE_JAR.exists():
        raise RuntimeError(
            f"Elle bridge uberjar not found at {BRIDGE_JAR}. Build with:\n"
            f"  cd {BRIDGE_DIR} && LEIN_SNAPSHOTS_IN_RELEASE=true lein uberjar"
        )
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
        json.dump(input_obj, f)
        path = f.name
    try:
        proc = subprocess.run(
            [str(JAVA_BIN), "-jar", str(BRIDGE_JAR), path],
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
            f"stderr: {proc.stderr[:500]}"
        )
    last_line = proc.stdout.strip().split("\n")[-1]
    return json.loads(last_line)


def _parse_verdict(result: dict) -> ElleVerdict:
    per_model = {
        entry["model"].lstrip(":"): bool(entry["valid"])
        for entry in result.get("per-model", [])
    }
    strongest = result.get("strongest-consistency")
    cp = result.get("closed-predicate") or {}
    cp_supported = bool(cp.get("supported", False))
    cp_strongest = cp.get("strongest-consistency") if cp_supported else None
    cp_per_model = ({
        entry["model"].lstrip(":"): bool(entry["valid"])
        for entry in cp.get("per-model", [])
    } if cp_supported else {})
    cp_anomalies = ([a.lstrip(":") for a in cp.get("anomaly-types", [])]
                    if cp_supported else [])
    return ElleVerdict(
        strongest_consistency=(strongest.lstrip(":") if strongest else None),
        per_model=per_model,
        anomaly_types=[a.lstrip(":") for a in result.get("anomaly-types", [])],
        closed_predicate_supported=cp_supported,
        closed_predicate_strongest=(
            cp_strongest.lstrip(":") if cp_strongest else None),
        closed_predicate_per_model=cp_per_model,
        closed_predicate_anomaly_types=cp_anomalies,
        closed_predicate_unsupported_reason=(
            None if cp_supported else cp.get("reason")),
    )


def classify(obs: Observation, timeout_s: float = 120.0) -> ElleVerdict:
    """Single-history classification. Pays full JVM startup."""
    result = _run_bridge(observation_to_history_json(obs), timeout_s)
    if not isinstance(result, dict):
        raise RuntimeError(f"Expected single result, got {type(result)}")
    return _parse_verdict(result)


def classify_batch(observations: list[Observation],
                   timeout_s: float = 180.0) -> list[ElleVerdict]:
    """Batch classification. One JVM startup; iterates inside Clojure."""
    payload = {"histories": [observation_to_history_json(o) for o in observations]}
    results = _run_bridge(payload, timeout_s)
    if not isinstance(results, list):
        raise RuntimeError(f"Expected list of results, got {type(results)}")
    return [_parse_verdict(r) for r in results]
