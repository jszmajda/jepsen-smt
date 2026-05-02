"""H10 bridge faithfulness audit — driver script.

Selects a curated subset of the boundary-map cases that exercise the
translation paths we care about (predicate reads, INSERT/DELETE,
real-time edges, abort, point reads). For each, dumps:
  - the JSON history the bridge gets fed (so the parallel Clojure
    script can read identical input).
  - the bridge's classify (rw-register) and classify-cp
    (closed-predicate) verdicts.

Run with main repo's venv:
  /Users/jess/src/jepsen-experiemnt/.venv/bin/python3 scripts/h10_bridge_audit/run_bridge.py
"""
from __future__ import annotations
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC = REPO_ROOT / "src"
SCRIPTS = REPO_ROOT / "scripts"
sys.path.insert(0, str(SRC))
sys.path.insert(0, str(SCRIPTS))

from e13_boundary_map import CASES  # type: ignore
from jepsen_smt.elle_bridge import (  # type: ignore
    classify_batch,
    observation_to_history_json,
)

# Curated subset — cover the translation paths we're auditing.
SELECTED = [
    "membership-phantom (eq)",                              # predicate=eq translates
    "value-phantom (all)",                                  # predicate=all translates
    "phantom (neq)",                                        # untranslatable
    "RYOW predicate",                                       # RYOW + untranslatable
    "aborted predicate reader",                             # abort handling
    "insert-phantom",                                       # INSERT op translation
    "delete-phantom",                                       # DELETE op translation
    "concurrent-INSERT both saw empty",                     # INSERT + RT edges + WW
    "delete-removes-from-pred-result",                      # DELETE + cross-tx + RT
    "S2-shape DELETE pred=all sequential",                  # DELETE + pred=all
    "INSERT-DELETE-INSERT-NULL (real-time forces last)",    # RT + multi-INSERT/DELETE
    "pred-read missing-row (real-time T0<T1)",              # RT-only signal
]


def main():
    out_dir = Path(__file__).parent / "fixtures"
    out_dir.mkdir(exist_ok=True)
    selected_cases = []
    for c in CASES:
        if c.name in SELECTED:
            selected_cases.append(c)
    if len(selected_cases) != len(SELECTED):
        missing = set(SELECTED) - {c.name for c in selected_cases}
        print(f"WARN: missing cases: {missing}", file=sys.stderr)

    print(f"Running {len(selected_cases)} curated cases through bridge...")
    verdicts = classify_batch([c.observation for c in selected_cases],
                              timeout_s=300.0)

    summary = []
    for c, v in zip(selected_cases, verdicts):
        history_json = observation_to_history_json(c.observation)
        slug = c.name.replace(" ", "_").replace("(", "").replace(")", "").replace(",", "_").replace("/", "_")
        with (out_dir / f"{slug}.json").open("w") as f:
            json.dump(history_json, f, indent=2)
        summary.append({
            "name": c.name,
            "slug": slug,
            "expected": c.expected,
            "bridge_rw": {
                "strongest": v.strongest_consistency,
                "per_model": v.per_model,
                "anomalies": v.anomaly_types,
            },
            "bridge_cp": {
                "supported": v.closed_predicate_supported,
                "strongest": v.closed_predicate_strongest,
                "per_model": v.closed_predicate_per_model,
                "anomalies": v.closed_predicate_anomaly_types,
                "unsupported_reason": v.closed_predicate_unsupported_reason,
            },
        })

    summary_path = Path(__file__).parent / "bridge_verdicts.json"
    with summary_path.open("w") as f:
        json.dump(summary, f, indent=2)
    print(f"wrote {summary_path}")
    for s in summary:
        rw = s["bridge_rw"]["strongest"] or "(none)"
        cp = (s["bridge_cp"]["strongest"] if s["bridge_cp"]["supported"]
              else "untranslatable")
        print(f"  {s['name']:50s}  expected={s['expected']:20s}  "
              f"rw={rw:24s}  cp={cp}")


if __name__ == "__main__":
    main()
