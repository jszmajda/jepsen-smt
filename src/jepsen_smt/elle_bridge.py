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


class PredicateReadShapeError(ValueError):
    """Raised by `observation_to_history_json` when an Observation's
    `predicate_reads` shape is inconsistent with the Skeleton's `pr` ops.

    R3 fix for F3 (RED_TEAM_H10_BRIDGE_R2.md): the bridge's Clojure side
    silently defaults a missing `tid/op_idx` entry in `predicate_reads`
    to `[]`, which is materially wrong when the correct result is
    non-empty. R2 demonstrated a single-character harness typo
    (`f"{tid}_{j}"` vs `f"{tid}/{j}"`) flips the verdict from
    `:strict-serializable` to `:serializable` (`[:G-single-realtime]`).

    Catching the typo at the harness boundary — *before* the JSON
    crosses into the Clojure subprocess — is what the R2 docstring
    described as 'the harness layer's job'. This exception makes that
    job actually exist.
    """


def observation_to_history_json(
    obs: Observation, *, validate_predicate_reads: bool = True
) -> dict:
    """Convert a Skeleton + Observation to the JSON shape the bridge
    expects.

    Per-tx fields: tid, aborted, start_ns, commit_ns, ops.
    Per-op fields: kind, key, value, observed, predicate (if pr).
    Top-level: predicate_reads — a flat {f"{tid}/{op_idx}": [(k, v), ...]}
    so the closed-predicate path can locate result sets by op location.

    F3 validation (R3, see RED_TEAM_H10_BRIDGE_R2.md;
    R4 aborted-tx exemption, see RED_TEAM_H10_BRIDGE_R3.md F3 latent
    regression risk):
      When `validate_predicate_reads=True` (default), every `pr` op in
      every COMMITTED transaction must have a matching `(tid, op_idx)`
      key in `obs.predicate_reads`. An empty result must be encoded as
      `obs.predicate_reads[(tid, j)] = []`, not by omission.
      A missing key raises `PredicateReadShapeError` naming the
      offending `(tid, j)` pair.

      Aborted transactions are EXEMPT from this validation: a tx that
      aborted before reaching its `pr` op legitimately has no
      observation to record, and the harness's abort-skip path
      (`harness.py` PostgreSQL driver, `obs.aborted.get(tid)` guards)
      produces exactly that shape. R3 default-True without this
      exemption introduced a latent crash path on aborted-before-pr
      observations; R4 closes it. Aborted-tx pr ops still serialize
      with the silent default (`[]`) on the bridge side, which is
      consistent with the cp checker treating aborted-tx ops as
      non-events anyway.

      Pass `validate_predicate_reads=False` to opt out entirely
      (preserves the pre-R3 behavior where missing keys silently
      default to `[]` inside the Clojure bridge for ALL txs).
      The opt-out is intended for regression probes that
      deliberately exercise the silent-default path (e.g. probe4.clj's
      `f3-missing-pr-entry`).

    See `scripts/h10_bridge_audit/probe4.clj` (`probe-f3-validation-*`)
    for the regression coverage that locks down both the strict-default
    and the opt-out behavior.
    """
    sk = obs.skeleton
    txns_json = []
    pr_results: dict[str, list] = {}

    if validate_predicate_reads:
        missing: list[tuple[int, int]] = []
        for tid, txn in enumerate(sk.transactions):
            # R4: aborted txs are exempt — their pr ops never executed,
            # so a missing entry is the legitimate observation.
            if obs.aborted.get(tid, False):
                continue
            for j, op in enumerate(txn.ops):
                if op.kind is OpKind.PREDICATE_READ:
                    if (tid, j) not in obs.predicate_reads:
                        missing.append((tid, j))
        if missing:
            sample = ", ".join(f"({t}, {o})" for t, o in missing[:5])
            more = "" if len(missing) <= 5 else f" (+{len(missing) - 5} more)"
            raise PredicateReadShapeError(
                f"Observation has {len(missing)} `pr` op(s) with no "
                f"matching `predicate_reads` entry: {sample}{more}. "
                f"Encode an empty result as "
                f"`obs.predicate_reads[(tid, op_idx)] = []`, not by "
                f"omission. (Pass validate_predicate_reads=False to "
                f"opt out — this disables the F3 typo-shield from "
                f"RED_TEAM_H10_BRIDGE_R2.md.)"
            )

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


def classify(
    obs: Observation,
    timeout_s: float = 120.0,
    *,
    validate_predicate_reads: bool = True,
) -> ElleVerdict:
    """Single-history classification. Pays full JVM startup."""
    result = _run_bridge(
        observation_to_history_json(
            obs, validate_predicate_reads=validate_predicate_reads
        ),
        timeout_s,
    )
    if not isinstance(result, dict):
        raise RuntimeError(f"Expected single result, got {type(result)}")
    return _parse_verdict(result)


def classify_batch(
    observations: list[Observation],
    timeout_s: float = 180.0,
    *,
    validate_predicate_reads: bool = True,
) -> list[ElleVerdict]:
    """Batch classification. One JVM startup; iterates inside Clojure."""
    payload = {
        "histories": [
            observation_to_history_json(
                o, validate_predicate_reads=validate_predicate_reads
            )
            for o in observations
        ]
    }
    results = _run_bridge(payload, timeout_s)
    if not isinstance(results, list):
        raise RuntimeError(f"Expected list of results, got {type(results)}")
    return [_parse_verdict(r) for r in results]
