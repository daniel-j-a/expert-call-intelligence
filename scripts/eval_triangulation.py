#!/usr/bin/env python3
"""
Disagreement-spotting eval on the synthetic calls (spec v0.2 §7.2 / §7.5).

The answer key is planted[].links in synthetic/plans.json (fixed 2026-12-04, before any run):
7 contradictions, 4 corroborations, 1 refinement, and 4 hard negatives ('unrelated': same
topic but a different country or period, which must not be called a contradiction).

Each planted claim is matched to the extracted claim from its call by meaning (Voyage
embeddings, cosine >= 0.70); then the stored claim_links row for the pair is compared with the
key. No Claude calls.

Pass bar (fixed before the first run): at least 80% of planted contradictions found as
contradictions, and no hard negative called a contradiction.

Also listed: contradictions the checker found between synthetic claims that weren't planted.
The generator writes background talk, so some may be real; they are for a person to read,
not scored.

Usage: python3 scripts/eval_triangulation.py [--save]
"""

import json
import sys
from pathlib import Path

from llm import load_env

load_env()

from db import admin                         # noqa: E402
from migrate_tier1 import embed_batch        # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
MATCH_MIN = 0.70
BAR_RECALL = 0.8


def _vec(v):
    return json.loads(v) if isinstance(v, str) else v


def _periods(text):
    """Seasons and years named in a claim: {'2026/27', '2026'}."""
    import re
    return set(re.findall(r"\b20\d\d/\d\d\b", text)) | set(re.findall(r"\b20\d\d\b(?!/)", text))


def _cos(a, b):
    import math
    dot = sum(x * y for x, y in zip(a, b))
    return dot / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)))


def main():
    db = admin()
    plans = {p["id"]: p for p in json.loads((ROOT / "synthetic" / "plans.json").read_text())["transcripts"]}
    key = [(f"{pid}:{c['id']}", l["to"], l["kind"]) for pid, p in plans.items()
           for c in p["planted"] for l in c.get("links", [])]
    needed = sorted({x for k in key for x in k[:2]})

    trans = {t["legacy_interview_id"]: t["id"] for t in db.table("transcripts")
             .select("id,legacy_interview_id").like("legacy_interview_id", "SYN%").execute().data}
    # English gloss for non-English calls (claims are extracted in English); matching aid only
    texts = {k: next(c.get("text_en") or c["text"] for c in plans[k.split(":")[0]]["planted"]
                     if c["id"] == k.split(":")[1]) for k in needed}
    vecs = dict(zip(needed, embed_batch([texts[k] for k in needed])))

    match = {}
    for k in needed:
        tid = trans.get(k.split(":")[0])
        rows = db.table("claims").select("id,claim_text,embedding").eq("transcript_id", tid).execute().data if tid else []
        periods = _periods(texts[k])
        # Prefer extracted claims naming the same season/year: "2026/27 harvest" must not match a 2027/28 claim.
        same = [r for r in rows if r["embedding"] and periods <= _periods(r["claim_text"])]
        best = max(((_cos(vecs[k], _vec(r["embedding"])), r) for r in (same or rows) if r["embedding"]),
                   key=lambda x: x[0], default=(0, None))
        match[k] = best[1]["id"] if best[0] >= MATCH_MIN else None

    syn_claims = set()
    for tid in trans.values():
        syn_claims |= {r["id"] for r in db.table("claims").select("id").eq("transcript_id", tid).execute().data}
    links = {}
    for i in range(0, len(syn_claims), 100):
        chunk = list(syn_claims)[i:i + 100]
        for r in db.table("claim_links").select("*").in_("from_claim_id", chunk).execute().data:
            links[frozenset((r["from_claim_id"], r["to_claim_id"]))] = r

    rows, planted_pairs = [], set()
    for a, b, want in key:
        ca, cb = match[a], match[b]
        got = None
        if ca and cb:
            planted_pairs.add(frozenset((ca, cb)))
            r = links.get(frozenset((ca, cb)))
            got = r["kind"] if r else "not compared"
        else:
            got = "claim not extracted"
        rows.append({"pair": f"{a} -> {b}", "expected": want, "got": got,
                     "ok": got == want or (want == "unrelated" and got in ("unrelated", "not compared"))})

    contra = [r for r in rows if r["expected"] == "contradicts"]
    found = sum(1 for r in contra if r["got"] == "contradicts")
    hard_neg = [r for r in rows if r["expected"] == "unrelated"]
    false_contra = sum(1 for r in hard_neg if r["got"] == "contradicts")
    recall = found / len(contra) if contra else None
    exact = sum(1 for r in rows if r["ok"])

    print(f"{'Planted pair':28s} {'expected':13s} got")
    for r in rows:
        print(f"{'✓' if r['ok'] else '✗'} {r['pair']:26s} {r['expected']:13s} {r['got']}")
    print(f"\nContradictions found: {found}/{len(contra)} (recall {recall:.2f}); "
          f"hard negatives called contradictions: {false_contra}/{len(hard_neg)}; "
          f"all planted relationships right: {exact}/{len(rows)}")

    extra = [r for p, r in links.items() if r["kind"] == "contradicts" and p not in planted_pairs]
    if extra:
        print(f"\nUnplanned contradictions between synthetic claims ({len(extra)}), for a person to read:")
        names = {}
        for r in extra[:15]:
            for cid in (r["from_claim_id"], r["to_claim_id"]):
                if cid not in names:
                    names[cid] = db.table("claims").select("claim_text").eq("id", cid).execute().data[0]["claim_text"]
            print(f"  {float(r['confidence']):.2f}  \"{names[r['from_claim_id']][:80]}\"  vs  \"{names[r['to_claim_id']][:80]}\"")

    ok = recall is not None and recall >= BAR_RECALL and false_contra == 0
    print(f"\n{'OK' if ok else 'BELOW BAR'} (bar: recall >= {BAR_RECALL}, no false contradictions on hard negatives)")
    return {"suite": "triangulation@synthetic", "passed": exact, "total": len(rows), "ok": ok,
            "metrics": {"contradiction_recall": recall, "false_contradictions_hard_negatives": false_contra,
                        "hard_negatives": len(hard_neg), "unplanned_contradictions": len(extra),
                        "per_pair": rows}}


if __name__ == "__main__":
    s = main()
    if "--save" in sys.argv:
        admin().table("eval_runs").insert(s).execute()
        print("saved to eval_runs")
