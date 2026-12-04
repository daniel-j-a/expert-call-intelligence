#!/usr/bin/env python3
"""
Phase 6: Simple RAG Agent - Keyword-based search + Claude synthesis

Works immediately without embeddings - filters experts by commodity/function keywords.
"""

import os
from anthropic import Anthropic
from supabase import create_client

# Configuration
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY")
ANTHROPIC_WORKSPACE_ID = os.environ.get("ANTHROPIC_WORKSPACE_ID")
from llm import load_env  # noqa: E402
load_env()
SUPABASE_URL = os.environ.get("SUPABASE_URL", "")
SUPABASE_KEY = os.environ.get("SUPABASE_PUBLISHABLE_KEY", "")

if not ANTHROPIC_API_KEY:
    raise ValueError("ANTHROPIC_API_KEY environment variable not set")

supabase = create_client(SUPABASE_URL, SUPABASE_KEY)
claude = Anthropic(
    api_key=ANTHROPIC_API_KEY,
    default_headers={"anthropic-workspace-id": ANTHROPIC_WORKSPACE_ID} if ANTHROPIC_WORKSPACE_ID else {}
)

def search_experts_by_keyword(keywords, limit=5):
    """Search experts by commodity, function, company, or other keywords"""
    import string

    results = supabase.table('interviews').select(
        'interview_id, expert_name, expert_title, expert_organization, '
        'commodity_l2, functions_tier_1, company_names, expert_seniority, summary'
    ).execute()

    if not results.data:
        return []

    # Filter by keyword matches (clean punctuation)
    matches = []
    keyword_lower = [k.lower().strip(string.punctuation) for k in keywords if k.strip(string.punctuation)]

    for row in results.data:
        score = 0

        # Check commodities (highest weight: 5 points)
        if row.get('commodity_l2'):
            for comm in row['commodity_l2']:
                if any(kw in comm.lower() for kw in keyword_lower):
                    score += 5

        # Check functions (high weight: 4 points)
        if row.get('functions_tier_1'):
            for func in row['functions_tier_1']:
                if any(kw in func.lower() for kw in keyword_lower):
                    score += 4

        # Check company names (high weight: 4 points)
        if row.get('company_names'):
            for comp in row['company_names']:
                if any(kw in comp.lower() for kw in keyword_lower):
                    score += 4

        # Check organization (medium weight: 3 points)
        if row.get('expert_organization'):
            org_lower = row['expert_organization'].lower()
            for kw in keyword_lower:
                if kw in org_lower:
                    score += 3

        # Check seniority (medium weight: 2 points)
        if row.get('expert_seniority'):
            seniority_lower = row['expert_seniority'].lower()
            for kw in keyword_lower:
                if kw in seniority_lower:
                    score += 2

        # Check summary/profile (low weight: 1 point)
        if row.get('summary'):
            summary_lower = row['summary'].lower()
            for kw in keyword_lower:
                if kw in summary_lower:
                    score += 1

        if score > 0:
            matches.append((score, row))

    # Sort by score and return top matches
    matches.sort(key=lambda x: x[0], reverse=True)
    return [m[1] for m in matches[:limit]]

def format_context(experts):
    """Format expert data for Claude"""
    if not experts:
        return "No relevant experts found in database."

    context = "## Retrieved Expert Profiles\n\n"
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

def answer_question(question, keywords=None):
    """Answer question using keyword search + Claude synthesis"""
    print(f"\n🔍 Question: {question}\n")

    # Extract keywords if not provided
    if not keywords:
        keywords = question.lower().split()

    # Search for relevant experts
    print("Searching expert database...")
    experts = search_experts_by_keyword(keywords, limit=5)

    if not experts:
        print("⚠️  No relevant experts found")
        return None

    print(f"✓ Found {len(experts)} relevant experts\n")

    # Format context
    context = format_context(experts)

    # Generate answer with Claude
    print("Generating answer...\n")
    system_prompt = """You are an expert advisor analyzing interview data from commodity market professionals.

When answering questions:
1. Cite specific experts and their roles
2. Synthesize insights and patterns
3. Be specific about commodities, functions, and contexts
4. Highlight consensus and disagreements
5. Note the confidence based on expert count and alignment"""

    message = claude.messages.create(
        model="claude-opus-4-5-20251101",
        max_tokens=1024,
        system=system_prompt,
        messages=[
            {
                "role": "user",
                "content": f"""Based on these expert insights, answer: {question}

{context}

Provide a comprehensive, well-sourced answer."""
            }
        ]
    )

    answer = message.content[0].text

    # Display output
    print(answer)
    print(f"\n📌 Sources ({len(experts)} experts):")
    for expert in experts:
        print(f"   • {expert.get('expert_name')} — {expert.get('expert_organization')}")

    return answer

def main():
    """Interactive chat mode"""
    print("\n" + "="*70)
    print("Expert Database RAG Agent (Keyword Search)")
    print("="*70)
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
        # Single question from command line
        question = " ".join(sys.argv[1:])
        answer_question(question)
    else:
        # Interactive mode
        main()
