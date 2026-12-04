#!/usr/bin/env python3
"""
Quick test of semantic search to verify embeddings are working
"""

import os
import requests
from supabase import create_client

VOYAGE_API_KEY = os.environ.get("VOYAGE_API_KEY")
from llm import load_env  # noqa: E402
load_env()
SUPABASE_URL = os.environ.get("SUPABASE_URL", "")
SUPABASE_KEY = os.environ.get("SUPABASE_PUBLISHABLE_KEY", "")

if not VOYAGE_API_KEY:
    raise ValueError("VOYAGE_API_KEY not set")

supabase = create_client(SUPABASE_URL, SUPABASE_KEY)

def get_embedding(text):
    """Get embedding from Voyage API"""
    response = requests.post(
        "https://api.voyageai.com/v1/embeddings",
        headers={
            "Authorization": f"Bearer {VOYAGE_API_KEY}",
            "Content-Type": "application/json"
        },
        json={"input": text, "model": "voyage-3-lite"},
        timeout=10
    )
    if response.status_code == 200:
        return response.json()['data'][0]['embedding']
    return None

print("Testing Semantic Search\n" + "=" * 60)

# Test queries
queries = [
    "strategy and M&A consulting",
    "soybeans commodities",
    "oil and gas energy",
    "procurement and sourcing"
]

for query in queries:
    print(f"\nQuery: '{query}'")
    print("-" * 60)

    embedding = get_embedding(query)
    if not embedding:
        print("✗ Failed to get embedding")
        continue

    try:
        results = supabase.rpc(
            'search_interviews',
            {
                'query_embedding': embedding,
                'similarity_threshold': 0.3,
                'match_count': 3
            }
        ).execute()

        if results.data:
            print(f"✓ Found {len(results.data)} experts:")
            for r in results.data:
                sim = r.get('similarity', 0)
                name = r.get('expert_name', 'Unknown')
                print(f"  • {name} (similarity: {sim:.2f})")
        else:
            print("⚠️  No results found")
    except Exception as e:
        print(f"✗ Error: {str(e)[:100]}")

print("\n" + "=" * 60)
print("Test complete!")
