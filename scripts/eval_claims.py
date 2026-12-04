#!/usr/bin/env python3
"""
Score claim extraction (spec v0.2 sections 7.1, 7.5 and Phase 0.5).

Synthetic transcripts: each planted claim (synthetic/plans.json) is matched to at most one
extracted claim by a Haiku matcher, then compared on kind, falsifiability and horizon_source.
Reports planted-claim recall, falsifiability precision/recall, horizon_source accuracy and
call-type accuracy. Extra extracted claims are counted but not scored as errors: the
generator adds background talk, so they may be legitimate.

Real transcripts (pilot measurements, no answer key): claims per call, falsifiable per call,
share with a stated horizon, share already past due, call type against the known split
(EX001-EX004 expert, the rest discovery), validity, cost.

Also writes review/claims_review.csv with the falsifiable claims from real expert calls, for
a human to check.

Usage: python3 scripts/eval_claims.py            (matcher cost: about $0.002 per synthetic transcript)
"""

import csv
import json
from datetime import date
from pathlib import Path

from llm import cost_usd, forced_tool_call

ROOT = Path(__file__).resolve().parent.parent
CLAIMS = ROOT / "pilot" / "claims"
TODAY = date(2026, 11, 30)
KNOWN_EXPERT_CALLS = {"EX001", "EX002", "EX003", "EX004"}

MATCH_TOOL = {
    "name": "record_matches",
    "description": "For each planted statement, the number of the extracted claim that expresses it.",
    "input_schema": {
        "type": "object",
        "properties": {
            "matches": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "planted_id": {"type": "string"},
                        "extracted_index": {"type": ["integer", "null"],
                                            "description": "null if no extracted claim expresses it"},
                    },
                    "required": ["planted_id", "extracted_index"],
                },
            }
        },
        "required": ["matches"],
    },
}


def match(planted, extracted):
    p = "\n".join(f"[{x['id']}] {x['text']}" for x in planted)
    e = "\n".join(f"[{i}] {c['claim_text']}" for i, c in enumerate(extracted))
    result, usage = forced_tool_call(
        MATCH_TOOL,
        "Planted statements (some in French; extracted claims are in English):\n" + p +
        "\n\nExtracted claims:\n" + e +
        "\n\nFor each planted statement, give the index of the extracted claim with the same "
        "substance (same subject and, where present, the same number, threshold and timeframe). "
        "Each extracted claim can match at most one planted statement. Use null when none matches.",
        max_tokens=2000,
    )
    return {m["planted_id"]: m["extracted_index"] for m in result["matches"]}, cost_usd(usage)


def score_synthetic(plans):
    rows, cost = [], 0.0
    call_type_hits = []
    for plan in plans:
        path = CLAIMS / f"{plan['id']}.json"
        if not path.exists():
            continue
        rec = json.loads(path.read_text())
        extracted = rec["result"]["claims"]
        matches, c = match(plan["planted"], extracted)
        cost += c
        call_type_hits.append((plan["id"], plan["call_type"], rec["result"]["call_type"]))
        for p in plan["planted"]:
            i = matches.get(p["id"])
            got = extracted[i] if isinstance(i, int) and 0 <= i < len(extracted) else None
            rows.append({"transcript": plan["id"], "planted": p, "got": got})
        rows.append({"transcript": plan["id"], "extra": len(extracted) - sum(
            1 for v in matches.values() if isinstance(v, int))})
    return rows, call_type_hits, cost


def pct(a, b):
    return f"{a}/{b} ({a / b:.0%})" if b else "n/a"


def report_synthetic(rows, call_types):
    planted = [r for r in rows if "planted" in r]
    found = [r for r in planted if r["got"]]
    print("SYNTHETIC: planted-claim answer key")
    print(f"  Planted claims found:            {pct(len(found), len(planted))}")
    print(f"  Extra claims (not planted):      {sum(r['extra'] for r in rows if 'extra' in r)}")
    kind_ok = sum(r["got"]["kind"] == r["planted"]["kind"] for r in found)
    print(f"  Kind correct (found claims):     {pct(kind_ok, len(found))}")
    tp = sum(r["got"]["is_falsifiable"] and r["planted"]["is_falsifiable"] for r in found)
    fp = sum(r["got"]["is_falsifiable"] and not r["planted"]["is_falsifiable"] for r in found)
    fn = sum((not r["got"]["is_falsifiable"]) and r["planted"]["is_falsifiable"] for r in found)
    print(f"  Falsifiability precision:        {pct(tp, tp + fp)}   (spec target >= 95%)")
    print(f"  Falsifiability recall:           {pct(tp, tp + fn)}")
    fals = [r for r in found if r["planted"]["is_falsifiable"] and r["got"]["is_falsifiable"]]
    hs_ok = sum(r["got"].get("horizon_source") == r["planted"]["horizon_source"] for r in fals)
    print(f"  Horizon stated/inferred correct: {pct(hs_ok, len(fals))}")
    ct_ok = sum(exp == got for _, exp, got in call_types)
    print(f"  Call type correct:               {pct(ct_ok, len(call_types))}  "
          + ", ".join(f"{t}: {got}" + ("" if exp == got else f" (expected {exp})") for t, exp, got in call_types))
    misses = [r for r in planted if not r["got"]]
    errors = [r for r in found if r["got"]["is_falsifiable"] != r["planted"]["is_falsifiable"]
              or r["got"]["kind"] != r["planted"]["kind"]
              or (r["planted"]["is_falsifiable"] and r["got"]["is_falsifiable"]
                  and r["got"].get("horizon_source") != r["planted"]["horizon_source"])]
    if misses or errors:
        print("  Details:")
        for r in misses:
            print(f"    MISSED {r['planted']['id']}: {r['planted']['text'][:90]}")
        for r in errors:
            p, g = r["planted"], r["got"]
            print(f"    {p['id']}: expected {p['kind']}/{'F' if p['is_falsifiable'] else 'NF'}/{p['horizon_source']}"
                  f", got {g['kind']}/{'F' if g['is_falsifiable'] else 'NF'}/{g.get('horizon_source')}"
                  f"  - {g['claim_text'][:80]}")


def report_real():
    recs = [json.loads(p.read_text()) for p in sorted(CLAIMS.glob("EX*.json"))]
    if not recs:
        return []
    print("\nREAL TRANSCRIPTS: pilot measurements")
    print(f"  {'id':6s} {'type':9s} {'claims':>6s} {'falsif.':>7s} {'stated':>6s} {'past due':>8s}  valid  cost")
    review = []
    for r in recs:
        cl = r["result"]["claims"]
        f = [c for c in cl if c["is_falsifiable"]]
        stated = sum(c.get("horizon_source") == "stated" for c in f)
        due = sum(1 for c in f if c.get("horizon_end") and c["horizon_end"] <= TODAY.isoformat())
        expected = "expert" if r["id"] in KNOWN_EXPERT_CALLS else "discovery"
        flag = "" if r["result"]["call_type"] == expected else f" (expected {expected})"
        print(f"  {r['id']:6s} {r['result']['call_type']:9s} {len(cl):6d} {len(f):7d} {stated:6d} {due:8d}  "
              f"{'yes' if r['valid'] else 'NO '}   ${r['cost_usd']:.4f}{flag}")
        if r["id"] in KNOWN_EXPERT_CALLS:
            for c in f:
                review.append({"transcript": r["id"], "call_date": r["call_date"], "claim": c["claim_text"],
                               "kind": c["kind"], "polarity": c["polarity"],
                               "horizon_source": c.get("horizon_source"), "horizon_end": c.get("horizon_end"),
                               "past_due": "yes" if c.get("horizon_end") and c["horizon_end"] <= TODAY.isoformat() else "no",
                               "verbatim": c.get("verbatim_span") or "",
                               "is_falsifiable_ok": "", "horizon_ok": "", "outcome": "", "note": ""})
    exp = [r for r in recs if r["id"] in KNOWN_EXPERT_CALLS]
    if exp:
        n = len(exp)
        allc = sum(len(r["result"]["claims"]) for r in exp)
        f = sum(sum(c["is_falsifiable"] for c in r["result"]["claims"]) for r in exp)
        print(f"  Expert calls: {allc / n:.1f} claims and {f / n:.1f} falsifiable per call "
              f"(spec assumption: 25-45 and 4-10)")
    print(f"  Total extraction cost: ${sum(r['cost_usd'] for r in recs):.4f} for {len(recs)} transcripts")
    return review


def main():
    plans = json.loads((ROOT / "synthetic" / "plans.json").read_text())["transcripts"]
    rows, call_types, cost = score_synthetic(plans)
    if rows:
        report_synthetic(rows, call_types)
    review = report_real()
    if review:
        out = ROOT / "review" / "claims_review.csv"
        with out.open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(review[0]))
            w.writeheader()
            w.writerows(review)
        print(f"  Wrote {len(review)} falsifiable claims for review to {out.relative_to(ROOT)}")
    print(f"\nMatcher cost: ${cost:.4f}")


if __name__ == "__main__":
    main()
