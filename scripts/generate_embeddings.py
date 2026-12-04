#!/usr/bin/env python3
"""
Generate embeddings for all expert profiles and store in Supabase pgvector.

Uses Voyage AI's voyage-3-lite model (512-dimensional embeddings).
"""

import os
import time
import requests
from pathlib import Path
from supabase import create_client

# Configuration
VOYAGE_API_KEY = os.environ.get("VOYAGE_API_KEY")
from llm import load_env  # noqa: E402
load_env()
SUPABASE_URL = os.environ.get("SUPABASE_URL", "")
SUPABASE_KEY = os.environ.get("SUPABASE_PUBLISHABLE_KEY", "")

if not VOYAGE_API_KEY:
    raise ValueError("VOYAGE_API_KEY environment variable not set")

supabase = create_client(SUPABASE_URL, SUPABASE_KEY)

def get_embedding(text, max_retries=5):
    """Get embedding from Voyage API with exponential backoff retry"""
    for attempt in range(max_retries):
        try:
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
            elif response.status_code == 429:
                # Rate limited - exponential backoff
                delay = (2 ** attempt) * 5
                print(f"    Rate limited. Waiting {delay}s...", flush=True)
                time.sleep(delay)
                continue
            else:
                print(f"    API error {response.status_code}: {response.text[:100]}")
                return None
        except Exception as e:
            print(f"    Error: {str(e)[:50]}")
            return None

    return None

def create_expert_profile_text(expert):
    """Create a text profile of the expert for embedding"""
    lines = []

    # Name and basic info
    lines.append(f"Expert: {expert.get('expert_name', 'Unknown')}")

    # Organization and title
    if expert.get('expert_organization'):
        lines.append(f"Organization: {expert['expert_organization']}")
    if expert.get('expert_title'):
        lines.append(f"Title: {expert['expert_title']}")
    if expert.get('expert_seniority'):
        lines.append(f"Seniority: {expert['expert_seniority']}")

    # Functions
    if expert.get('functions_tier_1'):
        lines.append(f"Functions: {', '.join(expert['functions_tier_1'])}")

    # Commodities
    if expert.get('commodity_l1') or expert.get('commodity_l2'):
        commodities = []
        if expert.get('commodity_l1'):
            commodities.extend(expert['commodity_l1'])
        if expert.get('commodity_l2'):
            commodities.extend(expert['commodity_l2'])
        if commodities:
            lines.append(f"Commodities: {', '.join(set(commodities))}")

    # Companies
    if expert.get('company_names'):
        lines.append(f"Companies: {', '.join(expert['company_names'])}")

    # Regulations & certifications
    if expert.get('regulations_certifications'):
        lines.append(f"Regulations & certifications: {', '.join(expert['regulations_certifications'])}")

    return " ".join(lines)

def main():
    print("=" * 80)
    print("GENERATING EMBEDDINGS FOR ALL EXPERTS")
    print("=" * 80 + "\n")

    # Fetch all experts from Supabase
    results = supabase.table('interviews').select(
        'interview_id, expert_name, expert_organization, expert_title, '
        'functions_tier_1, commodity_l1, commodity_l2, company_names, expert_seniority, '
        'regulations_certifications'
    ).execute()

    experts = results.data
    print(f"Found {len(experts)} experts to embed\n")

    embedded = 0
    failed = 0

    for expert in experts:
        ex_id = expert.get('interview_id')
        name = expert.get('expert_name', 'Unknown')

        print(f"[{ex_id}] {name}...", end=" ", flush=True)

        # Create profile text
        profile_text = create_expert_profile_text(expert)

        # Generate embedding
        embedding = get_embedding(profile_text)

        if not embedding:
            print("✗ Failed to generate embedding")
            failed += 1
            continue

        # Update Supabase with embedding
        try:
            supabase.table('interviews').update({
                'embedding': embedding
            }).eq('interview_id', ex_id).execute()

            print(f"✓ ({len(embedding)} dimensions)")
            embedded += 1

            # Rate limit - Voyage has ~100 req/min, wait to be safe
            time.sleep(0.8)
        except Exception as e:
            print(f"✗ Failed to store: {str(e)[:50]}")
            failed += 1

    # Summary
    print("\n" + "=" * 80)
    print("EMBEDDING SUMMARY")
    print("=" * 80)
    print(f"✓ Embedded: {embedded}/{len(experts)}")
    print(f"✗ Failed: {failed}")
    print("\nNext step: Create search function in Supabase SQL editor")
    print("=" * 80)

if __name__ == '__main__':
    main()
