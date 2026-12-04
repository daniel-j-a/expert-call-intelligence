#!/usr/bin/env python3
"""
BM25 (plain-text, no embeddings) vs semantic search on this project's data.

Compares recall@5 / precision@5 and latency for:
  semantic      voyage-3-lite query embedding vs stored profile embeddings (production setup)
  bm25-profile  BM25 over the same profile text that was embedded
  bm25-notes    BM25 over profile + interview notes (research_context)

Query sets:
  original    the 7 eval queries (use the database's own vocabulary)
  paraphrase  7 new queries with the same ground-truth rules, worded the way a user might
              ask without knowing the tags. Rules fixed before the first run (2026-11-30).

No Anthropic calls, one Voyage call. Nothing is written.
Usage: VOYAGE_API_KEY=... python3 scripts/compare_bm25.py
"""

import json
import math
import re
import time
from collections import Counter

from rag_hybrid import supabase, get_query_embedding, STOPWORDS, format_interview_notes
from generate_embeddings import create_expert_profile_text
from eval_rag import TEST_CASES, RETRIEVAL_K, expected_experts_for
import requests, os

PARAPHRASE_CASES = [
    {"query": "Who knows the EU anti-deforestation law for imports?",
     "rule": {"regulations_certifications": ["EUDR"]}},
    {"query": "chocolate supply chain experts",
     "rule": {"commodity_l2": ["Cocoa"], "commodity_l1": ["Cocoa"]}},
    {"query": "people who buy raw materials for manufacturers",
     "rule": {"functions_tier_1": ["Procurement & Sourcing"]}},
    {"query": "sustainability certification schemes for plantation oils",
     "rule": {"regulations_certifications": ["RSPO"]}},
    {"query": "copra and lauric oil market",
     "rule": {"commodity_l2": ["Coconut Oil"]}},
    {"query": "CPO and PKO pricing in Malaysia and Indonesia",
     "rule": {"commodity_l2": ["Palm Oil", "Palm Kernel"]}},
    {"query": "legal and policy compliance specialists",
     "rule": {"functions_tier_1": ["Regulatory & Compliance"]}},
]

TOKEN = re.compile(r"[a-z0-9]+")


def tokenize(text):
    return [t for t in TOKEN.findall(text.lower()) if len(t) > 1 and t not in STOPWORDS]


class BM25:
    """Okapi BM25, k1=1.5, b=0.75 - the standard defaults, untuned"""
    def __init__(self, docs, k1=1.5, b=0.75):
        self.docs = [Counter(tokenize(d)) for d in docs]
        self.lens = [sum(d.values()) for d in self.docs]
        self.avg = sum(self.lens) / len(self.lens)
        n = len(docs)
        df = Counter(t for d in self.docs for t in d)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}
        self.k1, self.b = k1, b

    def scores(self, query):
        q = tokenize(query)
        out = []
        for d, L in zip(self.docs, self.lens):
            s = 0.0
            for t in q:
                if t in d:
                    tf = d[t]
                    s += self.idf[t] * tf * (self.k1 + 1) / (tf + self.k1 * (1 - self.b + self.b * L / self.avg))
            out.append(s)
        return out


def cosine(a, b):
    return sum(x * y for x, y in zip(a, b)) / math.sqrt(sum(x * x for x in a) * sum(y * y for y in b))


rows = supabase.table('interviews').select(
    'interview_id, expert_name, expert_organization, expert_title, functions_tier_1, commodity_l1, '
    'commodity_l2, company_names, expert_seniority, regulations_certifications, embedding, '
    'research_context:extraction_jsonb->research_context'
).execute().data
names = [r['expert_name'] for r in rows]
profiles = [create_expert_profile_text(r) for r in rows]
notes = [p + "\n" + format_interview_notes(r.get('research_context') or {}) for p, r in zip(profiles, rows)]
doc_embs = [json.loads(r['embedding']) if isinstance(r['embedding'], str) else r['embedding'] for r in rows]

t0 = time.perf_counter()
indexes = {'bm25-profile': BM25(profiles), 'bm25-notes': BM25(notes)}
index_ms = (time.perf_counter() - t0) * 1000

all_cases = [('original', c) for c in TEST_CASES] + [('paraphrase', c) for c in PARAPHRASE_CASES]

# One batched Voyage call for all query embeddings (free tier is ~3 requests/min)
key = os.environ["VOYAGE_API_KEY"]
for attempt in range(6):
    r = requests.post("https://api.voyageai.com/v1/embeddings", headers={"Authorization": f"Bearer {key}"},
                      json={"input": [c['query'] for _, c in all_cases], "model": "voyage-3-lite"}, timeout=60)
    if r.status_code != 429:
        break
    time.sleep(25 * (attempt + 1))
r.raise_for_status()
q_embs = [d['embedding'] for d in sorted(r.json()['data'], key=lambda d: d['index'])]


def top_k(scores, threshold=None):
    ranked = sorted(zip(scores, names), reverse=True)
    if threshold is not None:
        ranked = [(s, n) for s, n in ranked if s > threshold]
    else:
        ranked = [(s, n) for s, n in ranked if s > 0]   # BM25: no shared terms = no match
    return [n for _, n in ranked[:RETRIEVAL_K]]


methods = ['semantic', 'bm25-profile', 'bm25-notes']
results = {m: {'original': [], 'paraphrase': []} for m in methods}
bm25_times = []

print(f"BM25 index build (21 docs, both variants): {index_ms:.1f} ms\n")
for (qset, case), q_emb in zip(all_cases, q_embs):
    expected = expected_experts_for(case['rule'])
    denom = min(RETRIEVAL_K, len(expected))
    line = f"[{qset[:4]}] {case['query'][:52]:52s}"
    for m in methods:
        if m == 'semantic':
            top = top_k([cosine(q_emb, e) for e in doc_embs], threshold=0.3)
        else:
            t = time.perf_counter()
            top = top_k(indexes[m].scores(case['query']))
            bm25_times.append((time.perf_counter() - t) * 1000)
        hit = len(set(top) & expected)
        recall = hit / denom
        precision = hit / len(top) if top else 0.0
        results[m][qset].append((recall, precision))
        line += f"  {m}: R={recall:.2f} P={precision:.2f}"
    print(line)

print(f"\n{'':14s}{'recall@5 orig':>15s}{'recall@5 para':>15s}{'precision orig':>16s}{'precision para':>16s}")
for m in methods:
    o, p = results[m]['original'], results[m]['paraphrase']
    avg = lambda xs, i: sum(x[i] for x in xs) / len(xs)
    print(f"{m:14s}{avg(o,0):15.2f}{avg(p,0):15.2f}{avg(o,1):16.2f}{avg(p,1):16.2f}")

# Latency of the live semantic path (embedding API + Supabase RPC), a few samples
lat = []
for q in ["Who understands the EUDR deforestation regulation?", "chocolate supply chain experts"]:
    t = time.perf_counter()
    emb = get_query_embedding(q)
    supabase.rpc('search_interviews', {'query_embedding': emb, 'similarity_threshold': 0.3, 'match_count': 5}).execute()
    lat.append((time.perf_counter() - t) * 1000)
print(f"\nLatency per query: BM25 {sum(bm25_times)/len(bm25_times):.2f} ms (local, in memory) | "
      f"semantic {min(lat):.0f}-{max(lat):.0f} ms (Voyage API + Supabase RPC, excl. rate-limit waits)")
