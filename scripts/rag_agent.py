#!/usr/bin/env python3
"""
Phase 6: RAG Agent - Answer questions about expert database

Uses hybrid search to retrieve relevant experts, then Claude to synthesize answers.
"""

import os
import json
from pathlib import Path
import requests
from anthropic import Anthropic
from supabase import create_client

# Configuration
VOYAGE_API_KEY = os.environ.get("VOYAGE_API_KEY", "")
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
ANTHROPIC_WORKSPACE_ID = os.environ.get("ANTHROPIC_WORKSPACE_ID", "")
from llm import load_env  # noqa: E402
load_env()
SUPABASE_URL = os.environ.get("SUPABASE_URL", "")
SUPABASE_KEY = os.environ.get("SUPABASE_PUBLISHABLE_KEY", "")

supabase = create_client(SUPABASE_URL, SUPABASE_KEY)
claude = Anthropic(
    api_key=ANTHROPIC_API_KEY,
    default_headers={"anthropic-workspace-id": ANTHROPIC_WORKSPACE_ID}
)

def get_embedding(text):
    """Get embedding from Voyage API"""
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
    except Exception as e:
        print(f"Embedding error: {str(e)[:50]}")
    return None

def search_experts(query, limit=5):
    """Search for relevant experts using hybrid search"""
    embedding = get_embedding(query)
    if not embedding:
        return []

    try:
        results = supabase.rpc(
            'search_interviews',
            {
                'query_embedding': embedding,
                'similarity_threshold': 0.4,
                'match_count': limit
            }
        ).execute()
        return results.data or []
    except Exception as e:
        print(f"Search error: {str(e)[:50]}")
        return []

def format_context(experts):
    """Format expert data for Claude context"""
    if not experts:
        return "No relevant experts found in database."

    context = "## Retrieved Expert Insights\n\n"
    for i, expert in enumerate(experts, 1):
        context += f"### Expert {i}: {expert.get('expert_name', 'Unknown')}\n"
        context += f"- **Organization:** {expert.get('expert_organization', 'N/A')}\n"
        context += f"- **Title:** {expert.get('expert_title', 'N/A')}\n"

        if expert.get('commodity_l2'):
            context += f"- **Commodities:** {', '.join(expert['commodity_l2'])}\n"
        if expert.get('functions_tier_1'):
            context += f"- **Functions:** {', '.join(expert['functions_tier_1'])}\n"

        if expert.get('summary'):
            context += f"- **Profile:** {expert['summary'][:300]}...\n"
        context += "\n"

    return context

def answer_question(question, search_limit=5):
    """Answer question using RAG: search + synthesize"""
    print(f"\n🔍 Question: {question}\n")

    # Search for relevant experts
    print("Searching expert database...")
    experts = search_experts(question, limit=search_limit)

    if not experts:
        print("⚠️  No relevant experts found")
        return None

    print(f"✓ Found {len(experts)} relevant experts\n")

    # Format context
    context = format_context(experts)

    # Generate answer with Claude
    print("Generating answer...")
    system_prompt = """You are an expert advisor with deep knowledge of commodity markets,
business functions, and expert networks. You answer questions about expert insights based on
interview data from your database.

When answering:
1. Cite specific experts and their insights
2. Synthesize patterns across experts
3. Highlight agreements and disagreements
4. Be specific about commodities, functions, and business contexts
5. Note confidence levels based on number of corroborating experts"""

    message = claude.messages.create(
        model="claude-opus-4-5-20251101",
        max_tokens=1024,
        system=system_prompt,
        messages=[
            {
                "role": "user",
                "content": f"""Based on the following expert insights from our database,
please answer this question: {question}

{context}

Provide a comprehensive answer that synthesizes insights from the experts above."""
            }
        ]
    )

    answer = message.content[0].text

    # Format output
    print(f"\n✅ Answer:\n")
    print(answer)
    print(f"\n📌 Sources: {len(experts)} experts")
    for expert in experts:
        print(f"   • {expert.get('expert_name')} ({expert.get('expert_organization')})")

    return answer

def chat_mode():
    """Interactive chat with the RAG agent"""
    print("\n" + "="*60)
    print("Expert Database RAG Agent")
    print("="*60)
    print("Ask questions about your expert database")
    print("Type 'quit' to exit\n")

    while True:
        question = input("Question: ").strip()
        if question.lower() in ['quit', 'exit', 'q']:
            print("\nGoodbye!")
            break

        if question:
            answer_question(question)

if __name__ == '__main__':
    import sys

    if len(sys.argv) > 1:
        # Answer single question
        question = " ".join(sys.argv[1:])
        answer_question(question)
    else:
        # Interactive mode
        chat_mode()
