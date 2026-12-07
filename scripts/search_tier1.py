#!/usr/bin/env python3
"""
Tier 1 search: hybrid expert search over the new tables, answers grounded in each expert's
profile, interview notes and on-record claims, and a search_log row for every question.

  search(question)        -> experts ranked by RRF (keyword + vector), plus how each matched
  answer(question, hits)  -> Haiku 5.5 answer and its cost (short, fixed shape: about 200 words)
  answer_stream(...)      -> the same answer, streamed as it's written (the app uses this)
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


def search(question, limit=5, include_discovery=False, synthetic_only=False):
    """Returns dict(experts, claims, path, matched_by, latency_ms).
    path is 'hybrid', 'keyword' (no vector match), 'vector' (no keyword match) or
    'keyword (vector failed: ...)'. A Voyage failure never passes silently.
    synthetic_only (demo mode) searches the synthetic test calls and nothing else."""
    t0 = time.time()
    db = admin()
    tsq = tsquery_for(question)
    try:
        emb = get_query_embedding(question)
        vector_error = None
    except SemanticSearchError as e:
        emb, vector_error = None, str(e)[:80]

    demo = {"synthetic_only": True} if synthetic_only else {}
    experts = db.rpc("search_experts_hybrid", {
        "query_tsquery": tsq, "query_embedding": emb, "match_count": limit,
        "include_discovery": include_discovery, **demo}).execute().data or []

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
                "match_count": limit * 10, **demo}).execute().data or []:
            lst = claims_by_expert.setdefault(c["expert_id"], [])
            if len(lst) < CLAIMS_PER_EXPERT:
                lst.append(c)
    for e in experts:
        e["claims"] = claims_by_expert.get(e["expert_id"], [])

    return {"experts": experts, "path": path, "matched_by": matched_by, "tsquery": tsq,
            "links": links_between(db, experts), "latency_ms": int((time.time() - t0) * 1000)}


SHOWN_LINKS = ("contradicts", "corroborates", "refines", "supersedes")


def links_between(db, experts):
    """Disagreements and agreements (claim_links) among the claims retrieved for this question,
    so the answer can say where experts are split. False alarms a reviewer rejected are left out."""
    by_id = {c["claim_id"]: (e, c) for e in experts for c in e["claims"]}
    if len(by_id) < 2:
        return []
    try:
        rows = db.table("claim_links").select("from_claim_id,to_claim_id,kind,confidence,rationale,settle_by,review_state") \
            .in_("from_claim_id", list(by_id)).in_("to_claim_id", list(by_id)) \
            .in_("kind", list(SHOWN_LINKS)).neq("review_state", "rejected").execute().data
    except Exception:          # claim_links not created yet
        return []
    out = []
    for r in sorted(rows, key=lambda r: (r["kind"] != "contradicts", -(float(r["confidence"] or 0)))):
        (ea, ca), (eb, cb) = by_id[r["from_claim_id"]], by_id[r["to_claim_id"]]
        out.append({**r, "a_expert": ea["full_name"], "a_claim": ca["claim_text"],
                    "b_expert": eb["full_name"], "b_claim": cb["claim_text"]})
    return out


def _claim_line(c):
    tag = c["kind"]
    if c["is_falsifiable"] and c.get("horizon_end"):
        tag += f", resolves by {c['horizon_end']}" + (" (date inferred)" if c.get("horizon_source") == "inferred" else "")
    if c.get("review_state") == "accepted":
        tag += ", reviewed"
    return f"- [{tag}; said {c.get('observed_at') or 'date unknown'}] {c['claim_text']}"


NOTES_CHARS = 1800        # per expert: profile + interview notes sent to Claude (relevant claims go in full)
ANSWER_MAX_TOKENS = 900   # ~250 words of answer, with room to finish the sentence
ANSWER_SYSTEM = RAG_SYSTEM_PROMPT + """

Write for a busy analyst: short, specific, no preamble, no repetition, no closing summary."""


def _notes(e):
    doc = (e.get("search_doc") or "").strip()
    return doc if len(doc) <= NOTES_CHARS else doc[:NOTES_CHARS].rsplit(" ", 1)[0] + " …"


def build_prompt(question, experts, links=()):
    parts = ["## Retrieved experts\n"]
    for i, e in enumerate(experts, 1):
        parts.append(f"### Expert {i}: {e['full_name']}, {e.get('current_title') or 'title unknown'}, "
                     f"{e.get('organisation') or 'organisation unknown'}")
        if e.get("discovery_only"):
            parts.append("(Interviewed as a potential client on a discovery call, not as a subject-matter expert: "
                         "a buyer's perspective.)")
        if e["claims"]:
            parts.append("On-record claims relevant to the question:")
            parts += [_claim_line(c) for c in e["claims"]]
        parts.append("Background notes:\n" + _notes(e))
        parts.append("")
    if links:
        parts.append("## How these experts' claims relate (from the disagreement check)\n")
        for l in links:
            parts.append(f"- {l['kind'].upper()}: {l['a_expert']} (\"{l['a_claim']}\") vs {l['b_expert']} "
                         f"(\"{l['b_claim']}\")."
                         + (f" Would be settled by: {l['settle_by']}" if l.get("settle_by") else ""))
        parts.append("")
    context = "\n".join(parts)
    return f"""Question: {question}

{context}

Answer in at most 200 words, in this shape:
**Answer:** one or two sentences that directly answer the question.
Then 3 to 5 bullets, each one specific point with the expert's name and when they said it
(e.g. "Camila (Nov 2026): ..."). Prefer on-record claims; say when a forecast hasn't resolved.
Only if two of the experts actually disagree, add one line: **Experts disagree:** who says what,
and what would settle it. If none disagree, leave that line out entirely.
If the evidence can't answer the question, say so in one sentence instead of padding.
Use only experts relevant to the question; skip the rest without comment.
Refer to experts by name and use they/them for them; the notes may say "he" or "his" but their
pronouns are unknown."""


def _request(question, experts, links):
    # Thinking off: on Haiku 5.5 it's on by default, delays the first words by seconds, and its
    # tokens count toward max_tokens (it cut answers off). Disabled is allowed at effort <= high.
    return dict(model=MODEL, max_tokens=ANSWER_MAX_TOKENS, output_config={"effort": "low"},
                thinking={"type": "disabled"},
                system=ANSWER_SYSTEM, messages=[{"role": "user", "content": build_prompt(question, experts, links)}])


def _finish(text, stop_reason):
    if stop_reason == "refusal":
        return "The model declined to answer this question."
    if stop_reason == "max_tokens":
        text += "\n\n*(answer cut off at the length limit)*"
    return text


def answer(question, experts, links=()):
    resp = client().messages.create(**_request(question, experts, links))
    text = next((b.text for b in resp.content if b.type == "text"), "")
    return _finish(text, resp.stop_reason), cost_usd(resp.usage)


def answer_stream(question, experts, links=(), out=None):
    """Yield the answer as it's written (for st.write_stream). When done, out["text"] and
    out["cost"] hold the full answer and its cost."""
    out = {} if out is None else out
    parts = []
    with client().messages.stream(**_request(question, experts, links)) as stream:
        for chunk in stream.text_stream:
            parts.append(chunk)
            yield chunk
        final = stream.get_final_message()
    text = "".join(parts)
    out["text"] = _finish(text, final.stop_reason)
    out["cost"] = cost_usd(final.usage)
    tail = out["text"][len(text):]
    if tail:
        yield tail


def log_question(question, found, cost, user_email=None, include_discovery=False, limit=5,
                 answered=True, synthetic_only=False, streamed=False):
    """search_log row for a question; returns its id (for the thumbs up/down)."""
    return admin().table("search_log").insert({
        "query": question, "search_path": found["path"], "user_email": user_email,
        "result_ids": [e["expert_id"] for e in found["experts"]],
        "matched_by": found["matched_by"], "latency_ms": found["latency_ms"],
        "answer_cost_usd": round(cost, 6) if answered else None,
        "options": {"limit": limit, "include_discovery": include_discovery, "answered": answered,
                    "model": MODEL, "synthetic_only": synthetic_only, "streamed": streamed,
                    "links": len(found["links"])}}).execute().data[0]["id"]


def ask(question, limit=5, include_discovery=False, with_answer=True, user_email=None, synthetic_only=False):
    """Search + answer + log in one call (CLI, evals). The app streams instead (answer_stream)."""
    found = search(question, limit=limit, include_discovery=include_discovery, synthetic_only=synthetic_only)
    text, cost = ("No relevant experts found.", 0.0)
    if found["experts"] and with_answer:
        text, cost = answer(question, found["experts"], found["links"])
    log_id = log_question(question, found, cost, user_email, include_discovery, limit, with_answer, synthetic_only)
    return {**found, "answer": text, "cost": cost, "log_id": log_id}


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
