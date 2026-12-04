#!/usr/bin/env python3
"""
Read-only retrieval diagnostic: why do some expected experts fall outside the top 5?

Ranks all 21 experts against every eval query (cosine similarity, no threshold)
under three variants and prints where each expected expert lands:

  A  current        stored embeddings, query embedded without input_type (= production)
  B  input_type     same profile text, Voyage input_type="document"/"query"
  C  no companies   profile without the company list, with input_type

Nothing is written to Supabase. Uses one Voyage call for queries and two for profiles.

Usage:
    VOYAGE_API_KEY=... python3 scripts/diagnose_retrieval.py
"""

import os
import json
import math
import time
import requests

from eval_rag import supabase, TEST_CASES, RETRIEVAL_K, expected_experts_for
from generate_embeddings import create_expert_profile_text

VOYAGE_API_KEY = os.environ.get("VOYAGE_API_KEY")
if not VOYAGE_API_KEY:
    raise SystemExit("VOYAGE_API_KEY not set")


def embed(texts, input_type=None):
    body = {"input": texts, "model": "voyage-3-lite"}
    if input_type:
        body["input_type"] = input_type
    for attempt in range(6):
        r = requests.post("https://api.voyageai.com/v1/embeddings",
                          headers={"Authorization": f"Bearer {VOYAGE_API_KEY}"},
                          json=body, timeout=60)
        if r.status_code != 429:
            break
        print(f"  (rate limited, waiting {25 * (attempt + 1)}s)", flush=True)
        time.sleep(25 * (attempt + 1))
    r.raise_for_status()
    return [d["embedding"] for d in sorted(r.json()["data"], key=lambda d: d["index"])]


def cosine(a, b):
    dot = sum(x * y for x, y in zip(a, b))
    return dot / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)))


rows = supabase.table('interviews').select(
    'interview_id, expert_name, expert_organization, expert_title, functions_tier_1, '
    'commodity_l1, commodity_l2, company_names, expert_seniority, regulations_certifications, embedding'
).execute().data
names = [r['expert_name'] for r in rows]

queries = [tc['query'] for tc in TEST_CASES]
profiles_full = [create_expert_profile_text(r) for r in rows]
profiles_lean = [create_expert_profile_text({**r, 'company_names': None}) for r in rows]

variants = {
    'A current':      ([json.loads(r['embedding']) if isinstance(r['embedding'], str) else r['embedding'] for r in rows],
                       embed(queries)),
    'B input_type':   (embed(profiles_full, 'document'), embed(queries, 'query')),
    'C no companies': (embed(profiles_lean, 'document'), embed(queries, 'query')),
}

summary = {v: [] for v in variants}
for qi, tc in enumerate(TEST_CASES):
    expected = expected_experts_for(tc['rule'])
    print(f"\n{'=' * 78}\nQ{qi + 1}: {tc['query']}   (expected {len(expected)})")
    for v, (doc_embs, q_embs) in variants.items():
        ranked = sorted(((cosine(q_embs[qi], e), n) for e, n in zip(doc_embs, names)), reverse=True)
        top = [n for _, n in ranked[:RETRIEVAL_K]]
        recall = len(set(top) & expected) / min(RETRIEVAL_K, len(expected))
        summary[v].append(recall)
        ranks = {n: i + 1 for i, (_, n) in enumerate(ranked)}
        exp_str = ', '.join(f"{n.split()[0]}#{ranks[n]}" for n in sorted(expected, key=ranks.get))
        print(f"  {v:15s} recall@{RETRIEVAL_K}={recall:.2f}  expected ranks: {exp_str}")
        if recall < 1:
            print("                  top5: " + ' | '.join(
                f"{n.split()[0]}{'' if n in expected else '*'} {s:.3f}" for s, n in ranked[:RETRIEVAL_K]))
            missed = [n for n in expected if n not in top]
            print("                  missed: " + ', '.join(f"{n} {dict((m, s) for s, m in ranked)[n]:.3f}" for n in missed))

print(f"\n{'=' * 78}\nAvg recall@{RETRIEVAL_K} over {len(TEST_CASES)} queries (* in top5 = not expected)")
for v, rs in summary.items():
    print(f"  {v:15s} {sum(rs) / len(rs):.2f}   per query: {' '.join(f'{r:.2f}' for r in rs)}")
