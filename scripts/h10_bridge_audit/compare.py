"""Compare bridge verdicts vs hand-driven Elle baselines.

Inputs:
  - bridge_verdicts.json (from run_bridge.py)
  - handcrafted_verdicts.json (from `lein run` writing JSON to file)

Output: a markdown table summarizing agreement/divergence and
per-anomaly differences.
"""
from __future__ import annotations
import json
import sys
from pathlib import Path


def normalize_consistency(s):
    if s is None: return None
    s = s.lstrip(":")
    return s


def main():
    here = Path(__file__).parent
    bridge = json.loads((here / "bridge_verdicts.json").read_text())
    hand = json.loads((here / "handcrafted_verdicts.json").read_text())

    by_name_hand = {h["name"]: h for h in hand}

    # Header
    print(f"| {'case':50s} | {'expected':17s} | {'bridge_rw':19s} | {'hand_rw':19s} | "
          f"{'rw_match':9s} | {'bridge_cp':19s} | {'hand_cp':19s} | {'cp_match':9s} |")
    print(f"|{'-'*52}|{'-'*19}|{'-'*21}|{'-'*21}|{'-'*11}|{'-'*21}|{'-'*21}|{'-'*11}|")

    divergences = []
    for b in bridge:
        h = by_name_hand.get(b["name"])
        if not h:
            continue
        expected = b["expected"]
        bridge_rw = b["bridge_rw"]["strongest"] or "(none)"
        hand_rw_raw = h["rw"]
        hand_rw = normalize_consistency(hand_rw_raw["strongest"]) if hand_rw_raw else "(none)"
        if hand_rw is None:
            hand_rw = "(none)"
        rw_match = "OK" if bridge_rw == hand_rw else "DIFF"

        bridge_cp_supported = b["bridge_cp"]["supported"]
        bridge_cp = (b["bridge_cp"]["strongest"] or "(none)") if bridge_cp_supported else "untranslatable"
        hand_cp_raw = h["cp"]
        if hand_cp_raw and hand_cp_raw.get("untranslatable"):
            hand_cp = "untranslatable"
        elif hand_cp_raw:
            hand_cp = normalize_consistency(hand_cp_raw["strongest"]) or "(none)"
        else:
            hand_cp = "(none)"
        cp_match = "OK" if bridge_cp == hand_cp else "DIFF"

        if rw_match != "OK" or cp_match != "OK":
            divergences.append({
                "name": b["name"],
                "expected": expected,
                "bridge_rw": bridge_rw, "hand_rw": hand_rw,
                "bridge_cp": bridge_cp, "hand_cp": hand_cp,
                "bridge_cp_anom": b["bridge_cp"].get("anomalies", []),
                "hand_cp_anom": [a.lstrip(":") for a in (hand_cp_raw or {}).get("anomalies", [])],
            })

        print(f"| {b['name']:50s} | {expected:17s} | {bridge_rw:19s} | {hand_rw:19s} | "
              f"{rw_match:9s} | {bridge_cp:19s} | {hand_cp:19s} | {cp_match:9s} |")

    print(f"\n{len(divergences)} divergences out of {len(bridge)} cases")
    if divergences:
        print("\nDivergence details:")
        for d in divergences:
            print(f"  - {d['name']}")
            if d['bridge_rw'] != d['hand_rw']:
                print(f"      rw: bridge={d['bridge_rw']} hand={d['hand_rw']}")
            if d['bridge_cp'] != d['hand_cp']:
                print(f"      cp: bridge={d['bridge_cp']} hand={d['hand_cp']}")
                print(f"        bridge_anom: {d['bridge_cp_anom']}")
                print(f"        hand_anom:   {d['hand_cp_anom']}")


if __name__ == "__main__":
    main()
