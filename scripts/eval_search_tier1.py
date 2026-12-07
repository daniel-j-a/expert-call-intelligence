#!/usr/bin/env python3
"""
Retrieval eval for Tier 1 hybrid search (RRF over keyword + vector on the experts table).
No Claude calls, so it's free.

Same 7 questions and ground-truth rules as the prototype eval (eval_rag.py, fixed 2026-11-24).
The rules run over the reviewed profile tags stored on each transcript (transcripts.profile_jsonb);
on 2026-12-04 they gave exactly the same people per question as the retired `interviews` table.
Rejected and synthetic transcripts don't count. Two truth sets:
  all relevant     anyone whose tags match the rule
  expert calls     the same, minus people whose only call was a discovery call. Spec v0.2 C5
                   says those aren't experts, so hybrid search excludes them by default.

The prototype search (interviews table) was dropped from the comparison when that table was
retired; its last scores are in eval_runs (metrics.recall_old).

Each question is embedded once (Voyage) and reused by both search settings.

Usage: python3 scripts/eval_search_tier1.py [--save]
"""

import functools

from llm import load_env

load_env()

import search_tier1                                     # noqa: E402
from db import admin                                    # noqa: E402

# One Voyage call per question, shared by both search settings
_embed = functools.lru_cache(maxsize=None)(search_tier1.get_query_embedding)
search_tier1.get_query_embedding = _embed

# Ground truth is defined by rules over the reviewed tags, not by hand-picked names, so
# expectations can't drift toward whatever retrieval returns. An expert is relevant if any
# listed tag group contains any listed value. Strategy & M&A is left out: nearly every expert
# carries it, so it can't discriminate. Copied unchanged from eval_rag.py.
TEST_CASES = [
    {"query": "Which experts know the palm oil supply chain?",
     "rule": {"commodity_l2": ["Palm Oil", "Palm Kernel"]}},
    {"query": "Who can talk about coconut oil?",
     "rule": {"commodity_l2": ["Coconut Oil"]}},
    {"query": "Experts on cocoa and cocoa products",
     "rule": {"commodity_l2": ["Cocoa"], "commodity_l1": ["Cocoa"]}},
    {"query": "Who understands the EUDR deforestation regulation?",
     "rule": {"regulations_certifications": ["EUDR"]}},
    {"query": "Experts familiar with RSPO certified sustainable palm oil",
     "rule": {"regulations_certifications": ["RSPO"]}},
    {"query": "procurement and sourcing experts",
     "rule": {"functions_tier_1": ["Procurement & Sourcing"]}},
    {"query": "regulatory and compliance expertise",
     "rule": {"functions_tier_1": ["Regulatory & Compliance"]}},
]

# Fixed before the first run on the validated data (2026-11-24). Don't loosen after seeing results.
RETRIEVAL_K = 5
PASS_CRITERIA = {"recall_at_k": 0.8}


def _tags(profile):
    t = (profile or {}).get("taxonomy") or {}
    com, fn = t.get("commodities") or {}, t.get("functions") or {}
    return {
        "commodity_l1": {x.get("category") for x in com.get("level_1_categories") or []},
        "commodity_l2": {x.get("commodity") for x in com.get("level_2_commodities") or []},
        "functions_tier_1": {x.get("function") for x in fn.get("tier_1") or []},
        "regulations_certifications": set(t.get("regulations_certifications") or []),
    }


@functools.lru_cache(maxsize=1)
def _tagged_people():
    """[(expert names on the call, tags)] for every real, non-rejected transcript"""
    db = admin()
    trans = db.table("transcripts").select("engagement_id,profile_jsonb,is_synthetic,state").execute().data
    ee = db.table("engagement_experts").select("engagement_id,expert_id").execute().data
    names = {e["id"]: e["full_name"] for e in db.table("experts").select("id,full_name").execute().data}
    return [({names[x["expert_id"]] for x in ee if x["engagement_id"] == t["engagement_id"]},
             _tags(t["profile_jsonb"]))
            for t in trans if not t["is_synthetic"] and t["state"] != "rejected"]


def expected_experts_for(rule):
    """Experts whose reviewed tags match the rule"""
    out = set()
    for people, tags in _tagged_people():
        if any(tags.get(col, set()) & set(values) for col, values in rule.items()):
            out |= people
    return out


def direct_expert_names():
    db = admin()
    eng = [r["id"] for r in db.table("engagements").select("id").neq("kind", "discovery").execute().data]
    ids = [r["expert_id"] for r in db.table("engagement_experts").select("expert_id").in_("engagement_id", eng).execute().data]
    return {r["full_name"] for r in db.table("experts").select("full_name,is_synthetic").in_("id", ids).execute().data
            if not r["is_synthetic"]}


def score(retrieved, truth):
    tp = retrieved & truth
    recall = len(tp) / min(RETRIEVAL_K, len(truth)) if truth else None
    precision = len(tp) / len(retrieved) if retrieved else (1.0 if not truth else 0.0)
    return recall, precision, sorted(truth - retrieved)


def fmt(x):
    return "  n/a" if x is None else f"{x:5.2f}"


def main():
    direct = direct_expert_names()
    print(f"Experts with at least one expert call (not discovery-only): {len(direct)}\n")
    rows = []
    for tc in TEST_CASES:
        q = tc["query"]
        truth_all = expected_experts_for(tc["rule"])
        truth_direct = truth_all & direct
        new = search_tier1.search(q, limit=RETRIEVAL_K)
        new_d = search_tier1.search(q, limit=RETRIEVAL_K, include_discovery=True)
        r = {
            "q": q, "n_all": len(truth_all), "n_direct": len(truth_direct),
            "new_direct": score({e["full_name"] for e in new["experts"]}, truth_direct),
            "newd_all": score({e["full_name"] for e in new_d["experts"]}, truth_all),
            "paths": (new["path"], new_d["path"]),
            "matched": new_d["matched_by"],
        }
        rows.append(r)

    print(f"Recall@{RETRIEVAL_K} (precision)        relevant    hybrid      hybrid+discovery")
    print(f"{'':38s}all/expert  vs expert   vs all")
    for r in rows:
        print(f"{r['q'][:38]:38s} {r['n_all']:3d}/{r['n_direct']:<3d}  "
              f"{fmt(r['new_direct'][0])} ({fmt(r['new_direct'][1])})  "
              f"{fmt(r['newd_all'][0])} ({fmt(r['newd_all'][1])})")

    def avg(key, i=0):
        vals = [r[key][i] for r in rows if r[key][i] is not None]
        return sum(vals) / len(vals) if vals else None

    print(f"\n{'Average':38s}           "
          f"{fmt(avg('new_direct'))} ({fmt(avg('new_direct', 1))})  "
          f"{fmt(avg('newd_all'))} ({fmt(avg('newd_all', 1))})")
    bar = PASS_CRITERIA["recall_at_k"]
    for key, label in (("new_direct", "hybrid"), ("newd_all", "hybrid+discovery")):
        passed = sum(1 for r in rows if r[key][0] is not None and r[key][0] >= bar)
        scored = sum(1 for r in rows if r[key][0] is not None)
        print(f"  pass (recall >= {bar}): {label:17s} {passed}/{scored}")

    print("\nSearch paths (hybrid | hybrid+discovery) and how hybrid+discovery results matched:")
    for r in rows:
        print(f"  {r['q'][:38]:38s} {' | '.join(p[:28] for p in r['paths'])}  {r['matched']}")
    print("\nMissed by hybrid (expert-call truth):")
    for r in rows:
        if r["new_direct"][2]:
            print(f"  {r['q'][:38]:38s} {', '.join(r['new_direct'][2])}")

    # The tracked number is hybrid+discovery vs all relevant: the only setting where the pool
    # is big enough (21 people) for recall to mean something. ok = at least 80% of questions
    # pass the recall bar (6 of 7 today), fixed 2026-12-01.
    passed = sum(1 for r in rows if r["newd_all"][0] is not None and r["newd_all"][0] >= bar)
    total = sum(1 for r in rows if r["newd_all"][0] is not None)
    builtin_ok = total > 0 and passed >= 0.8 * total
    custom = run_custom(custom_questions())
    c_passed = sum(1 for r in custom if r["passed"])
    custom_ok = not custom or c_passed >= 0.8 * len(custom)
    summary = {
        "suite": "retrieval@tier1", "passed": passed, "total": total, "ok": builtin_ok and custom_ok,
        "metrics": {
            "recall_hybrid_discovery": avg("newd_all"), "precision_hybrid_discovery": avg("newd_all", 1),
            "recall_hybrid_default": avg("new_direct"),
            "experts_with_expert_calls": len(direct),
            "custom": {"passed": c_passed, "total": len(custom), "per_question": custom},
            "per_question": [{"q": r["q"], "recall": r["newd_all"][0], "precision": r["newd_all"][1],
                              "missed": r["newd_all"][2], "path": r["paths"][1]} for r in rows],
        },
    }
    if custom:
        print(f"\nYour questions: {c_passed}/{len(custom)} pass")
    print(f"\nTracked: hybrid+discovery {passed}/{total} pass -> {'OK' if summary['ok'] else ('NOTHING MEASURED' if not total else 'BELOW BAR')}")
    return summary


# User-defined questions (table eval_questions, eval_questions.sql) ----------------------------
def custom_questions(synthetic=False):
    """Active user-defined questions for the real data (synthetic=False) or the demo (True).
    [] when the table hasn't been created yet."""
    try:
        return admin().table("eval_questions").select("id,query,expected_expert_ids,created_by,created_at") \
            .eq("active", True).eq("is_synthetic", synthetic).order("created_at").execute().data
    except Exception:
        return []


def run_custom(questions, synthetic_only=False):
    """Search each question and score it against the experts the author said should come back
    (same recall@5 bar as the built-in seven). A search that errors is recorded, not raised."""
    names = {e["id"]: e["full_name"] for e in admin().table("experts").select("id,full_name").execute().data}
    bar = PASS_CRITERIA["recall_at_k"]
    out = []
    for q in questions:
        truth = {names[i] for i in q["expected_expert_ids"] if i in names}
        row = {"id": q["id"], "q": q["query"], "expected": sorted(truth)}
        try:
            res = search_tier1.search(q["query"], limit=RETRIEVAL_K, include_discovery=True, synthetic_only=synthetic_only)
            recall, precision, missed = score({e["full_name"] for e in res["experts"]}, truth)
            row.update(recall=recall, precision=precision, missed=missed, path=res["path"],
                       found=[e["full_name"] for e in res["experts"]],
                       passed=recall is not None and recall >= bar)
        except Exception as e:
            row.update(recall=None, precision=None, missed=sorted(truth), path=f"error: {str(e)[:80]}", found=[], passed=False)
        out.append(row)
    return out


def save(summary):
    admin().table("eval_runs").insert(summary).execute()


if __name__ == "__main__":
    import sys
    s = main()
    if "--save" in sys.argv:
        save(s)
        print("saved to eval_runs")
