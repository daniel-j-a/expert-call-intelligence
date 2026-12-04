#!/usr/bin/env python3
"""
Phase 5: Hybrid Search - Keyword + Semantic

Example queries:
- "experts in wheat and strategy"
- "financial services companies"
- "regulation and compliance"
"""

import os
import json
from pathlib import Path
import requests
from supabase import create_client

VOYAGE_API_KEY = os.environ.get("VOYAGE_API_KEY", "")
from llm import load_env  # noqa: E402
load_env()
SUPABASE_URL = os.environ.get("SUPABASE_URL", "")
SUPABASE_KEY = os.environ.get("SUPABASE_PUBLISHABLE_KEY", "")

supabase = create_client(SUPABASE_URL, SUPABASE_KEY)

def get_embedding(text):
    """Get query embedding from Voyage API"""
    response = requests.post(
        "https://api.voyageai.com/v1/embeddings",
        headers={
            "Authorization": f"Bearer {VOYAGE_API_KEY}",
            "Content-Type": "application/json"
        },
        json={"input": text, "model": "voyage-3-lite"}
    )
    if response.status_code == 200:
        return response.json()['data'][0]['embedding']
    return None

def hybrid_search(query, limit=5):
    """Search using semantic similarity + keyword filtering"""
    
    print(f"\n📊 Hybrid Search: '{query}'\n")
    
    # Get query embedding
    embedding = get_embedding(query)
    if not embedding:
        print("❌ Failed to generate query embedding")
        return
    
    # Semantic search via pgvector
    results = supabase.rpc(
        'search_interviews',
        {
            'query_embedding': embedding,
            'similarity_threshold': 0.5,
            'match_count': limit
        }
    ).execute()
    
    if not results.data:
        print("No results found")
        return
    
    # Display results
    for i, result in enumerate(results.data, 1):
        print(f"{i}. {result['expert_name']} @ {result['expert_organization']}")
        print(f"   Title: {result['expert_title']}")
        if result['commodity_l2']:
            print(f"   Commodities: {', '.join(result['commodity_l2'])}")
        if result['functions_tier_1']:
            print(f"   Functions: {', '.join(result['functions_tier_1'])}")
        if result['summary']:
            print(f"   Summary: {result['summary'][:150]}...")
        print()

if __name__ == '__main__':
    # Example queries
    queries = [
        "experts in commodities and strategy",
        "regulatory compliance specialists",
        "financial services and due diligence"
    ]
    
    for query in queries:
        hybrid_search(query, limit=3)
