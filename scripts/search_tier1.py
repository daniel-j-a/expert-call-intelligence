#!/usr/bin/env python3
"""
Tier 1 search: hybrid expert search over the new tables, answers grounded in each expert's
profile, interview notes and on-record claims, and a search_log row for every question.

  search(question)        -> experts ranked by RRF (keyword + vector), plus how each matched
  answer(question, hits)  -> Haiku 5.5 answer and its cost
  ask(question)           -> search + answer + log; returns everything the app shows
  rate(log_id, +1/-1)     -> thumbs up/down on a logged answer

The SQL lives in tier1_search.sql. Uses the Supabase secret key: server-side only.

Usage: python3 scripts/search_tier1.py "Who knows the palm oil supply chain?" [--no-answer]
"""

import re
import sys
import time

from llm import MODEL, client, cost_usd, load_env

load_env()

from db import admin                                                   # noqa: E402
from search_common import (RAG_SYSTEM_PROMPT, SemanticSearchError,      # noqa: E402
                           get_query_embedding, query_keywords)

CLAIMS_PER_EXPERT = 4


def tsquery_for(question):
    """Content words OR-ed with prefix matching: 'palm:* | oil:* | eudr:*'"""
    words = [re.sub(r"[^a-z0-9]", "", w) for w in query_keywords(question)]
    return " | ".join(f"{w}:*" for w in dict.fromkeys(words) if len(w) > 2)


def search(question, limit=5, include_discovery=False):
    """Returns dict(experts, claims, path, matched_by, latency_ms).
    path is 'hybrid', 'keyword' (no vector match), 'vector' (no keyword match) or
    'keyword (vector failed: ...)'. A Voyage failure never passes silently."""
    t0 = time.time()
    db = admin()
    tsq = tsquery_for(question)
    try:
        emb = get_query_embedding(question)
        vector_error = None
    except SemanticSearchError as e:
        emb, vector_error = None, str(e)[:80]

    experts = db.rpc("search_experts_hybrid", {
        "query_tsquery": tsq, "query_embedding": emb, "match_count": limit,
        "include_discovery": include_discovery}).execute().data or []

    matched_by = {"both": 0, "keyword": 0, "vector": 0}
    for e in experts:
        e["matched_by"] = ("both" if e["keyword_rank"] and e["vector_rank"]
                           else "keyword" if e["keyword_rank"] else "vector")
        matched_by[e["matched_by"]] += 1
    if vector_error:
        path = f"keyword (vector failed: {vector_error})"
    elif matched_by["both"] or (matched_by["keyword"] and matched_by["vector"]):
        path = "hybrid"
    else:
        path = "keyword" if matched_by["keyword"] else "vector"

    # Profiles and on-record claims for the experts found (two queries)
    claims_by_expert = {}
    if experts:
        ids = [e["expert_id"] for e in experts]
        docs = {r["id"]: r["search_doc"] for r in
                db.table("experts").select("id,search_doc").in_("id", ids).execute().data}
        for e in experts:
            e["search_doc"] = docs.get(e["expert_id"]) or ""
        for c in db.rpc("search_claims_hybrid", {
                "query_tsquery": tsq, "query_embedding": emb, "expert_ids": ids,
                "match_count": limit * 10}).execute().data or []:
            lst = claims_by_expert.setdefault(c["expert_id"], [])
            if len(lst) < CLAIMS_PER_EXPERT:
                lst.append(c)
    for e in experts:
        e["claims"] = claims_by_expert.get(e["expert_id"], [])

    return {"experts": experts, "path": path, "matched_by": matched_by, "tsquery": tsq,
            "latency_ms": int((time.time() - t0) * 1000)}


def _claim_line(c):
    tag = c["kind"]
    if c["is_falsifiable"] and c.get("horizon_end"):
        tag += f", resolves by {c['horizon_end']}" + (" (date inferred)" if c.get("horizon_source") == "inferred" else "")
    if c.get("review_state") == "accepted":
        tag += ", reviewed"
    return f"- [{tag}; said {c.get('observed_at') or 'date unknown'}] {c['claim_text']}"


def build_prompt(question, experts):
    parts = ["## Retrieved experts\n"]
    for i, e in enumerate(experts, 1):
        parts.append(f"### Expert {i}: {e['full_name']}")
        parts.append(f"- **Organisation:** {e.get('organisation') or 'N/A'}")
        parts.append(f"- **Title:** {e.get('current_title') or 'N/A'}")
        if e.get("discovery_only"):
            parts.append("- **Note:** interviewed as a potential client (discovery call), not as a "
                         "subject-matter expert; treat views as a buyer's perspective")
        parts.append("\n" + e["search_doc"].strip())
        if e["claims"]:
            parts.append("\n**On-record claims relevant to the question:**")
            parts += [_claim_line(c) for c in e["claims"]]
        parts.append("")
    context = "\n".join(parts)
    return f"""Based on the following expert insights from our database,
please answer this question: {question}

{context}

Provide a comprehensive answer that synthesizes insights from the experts above.
Where an on-record claim supports a point, use it, and say when a forecast has not resolved yet.
Refer to each expert by name or as "the expert", and use they/them for them; the notes may
say "he" or "his" but the experts' pronouns are unknown."""


def answer(question, experts):
    resp = client().messages.create(
        model=MODEL, max_tokens=4000, output_config={"effort": "low"},
        system=RAG_SYSTEM_PROMPT,
        messages=[{"role": "user", "content": build_prompt(question, experts)}])
    if resp.stop_reason == "refusal":
        text = "The model declined to answer this question."
    else:
        text = next((b.text for b in resp.content if b.type == "text"), "")
        if resp.stop_reason == "max_tokens":
            text += "\n\n*(answer cut off at the length limit)*"
    return text, cost_usd(resp.usage)


def ask(question, limit=5, include_discovery=False, with_answer=True, user_email=None):
    found = search(question, limit=limit, include_discovery=include_discovery)
    text, cost = ("No relevant experts found.", 0.0)
    if found["experts"] and with_answer:
        text, cost = answer(question, found["experts"])
    row = admin().table("search_log").insert({
        "query": question, "search_path": found["path"], "user_email": user_email,
        "result_ids": [e["expert_id"] for e in found["experts"]],
        "matched_by": found["matched_by"], "latency_ms": found["latency_ms"],
        "answer_cost_usd": round(cost, 6) if with_answer else None,
        "options": {"limit": limit, "include_discovery": include_discovery, "answered": with_answer,
                    "model": MODEL}}).execute().data[0]
    return {**found, "answer": text, "cost": cost, "log_id": row["id"]}


def rate(log_id, rating):
    """rating: 1 (thumbs up), -1 (thumbs down) or None (cleared)"""
    admin().table("search_log").update({"rating": rating}).eq("id", log_id).execute()


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not args:
        sys.exit(__doc__)
    r = ask(args[0], include_discovery="--discovery" in sys.argv, with_answer="--no-answer" not in sys.argv)
    print(f"path: {r['path']}  matched_by: {r['matched_by']}  tsquery: {r['tsquery']}  {r['latency_ms']} ms")
    for e in r["experts"]:
        print(f"  {e['score']:.4f}  {e['matched_by']:7s}  kw#{e['keyword_rank']}  vec#{e['vector_rank']}  "
              f"{e['full_name']} ({e.get('organisation')}){'  [discovery]' if e['discovery_only'] else ''}"
              f"  claims: {len(e['claims'])}")
    if "--no-answer" not in sys.argv:
        print("\n" + r["answer"] + f"\n\ncost ${r['cost']:.4f}")
