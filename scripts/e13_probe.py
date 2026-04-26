"""E13's fast-fail probe: compare our SMT inference oracle against
Elle on the 6 textbook anomaly fixtures.

Pass criterion (per PLAN.md): E13 returns the same `strongest`
consistency model as Elle on every fixture (to within the
strict-serializable / serializable equivalence we accept since we
don't yet record real-time observations).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "fixtures"))
import textbook_anomalies as tb

from jepsen_smt.elle_bridge import classify_batch as elle_classify_batch
from jepsen_smt.inference import classify as e13_classify

# reuse the same synthesis function from the ground-truth script
sys.path.insert(0, str(Path(__file__).parent))
from e13_ground_truth import fixture_to_skeleton_obs


def normalize(model_name: str | None) -> str:
    if model_name is None:
        return "(none)"
    # Treat strict-serializable and serializable as the same band for
    # comparison (we don't have real-time obs yet).
    if model_name in ("strict-serializable", "serializable"):
        return "ser"
    if model_name == "snapshot-isolation":
        return "si"
    if model_name == "read-committed":
        return "rc"
    return model_name


def main() -> int:
    print("E13 probe: SMT inference vs Elle on textbook fixtures\n")
    pairs = [(f, *fixture_to_skeleton_obs(f)) for f in tb.ALL]
    obs_list = [p[2] for p in pairs]

    print("Calling Elle (one JVM startup)...")
    elle_verdicts = elle_classify_batch(obs_list, timeout_s=300.0)

    print("Calling E13 (Z3, in-process)...")
    e13_verdicts = [e13_classify(obs) for obs in obs_list]

    print(f"\n{'fixture':22s}  {'Elle':22s}  {'E13':22s}  agree?")
    print("-" * 78)
    agree = 0
    differ_details = []
    for (f, _sk, _obs), elle_v, e13_v in zip(pairs, elle_verdicts, e13_verdicts):
        elle_n = normalize(elle_v.strongest_consistency)
        e13_n = normalize(e13_v.strongest_consistency)
        ok = elle_n == e13_n
        if ok:
            agree += 1
        marker = "OK" if ok else "DIFFER"
        print(f"  {f.name:22s}  {(elle_v.strongest_consistency or '(none)'):22s}"
              f"  {(e13_v.strongest_consistency or '(none)'):22s}  {marker}")
        if not ok:
            differ_details.append((f.name, elle_v, e13_v))

    if differ_details:
        print("\n--- Disagreement diagnostics ---")
        for name, elle_v, e13_v in differ_details:
            print(f"\n{name}:")
            print(f"  Elle  per-model: {elle_v.per_model}")
            print(f"  Elle  anomalies: {elle_v.anomaly_types}")
            print(f"  E13   per-model: {e13_v.per_model}")
            for note in e13_v.notes:
                print(f"  E13   note: {note}")

    print(f"\n{agree}/{len(pairs)} fixtures match between E13 and Elle")

    out_path = Path("runs/e13/probe-vs-elle.jsonl")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w") as f:
        for (fix, _sk, _obs), elle_v, e13_v in zip(pairs, elle_verdicts, e13_verdicts):
            f.write(json.dumps({
                "fixture": fix.name,
                "elle_strongest": elle_v.strongest_consistency,
                "elle_per_model": elle_v.per_model,
                "elle_anomaly_types": elle_v.anomaly_types,
                "e13_strongest": e13_v.strongest_consistency,
                "e13_per_model": e13_v.per_model,
                "e13_notes": e13_v.notes,
            }) + "\n")
    print(f"records: {out_path}")
    return 0 if agree == len(pairs) else 1


if __name__ == "__main__":
    sys.exit(main())
