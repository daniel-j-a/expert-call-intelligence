#!/usr/bin/env python3
"""
Phase 6: Hybrid RAG Agent - Semantic + Keyword Search

Uses embeddings for semantic similarity (primary) + keyword search (fallback).
Combines both signals for better retrieval quality.
"""

import os
import json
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

# ============================================================================
# RETRIEVAL: SEMANTIC SEARCH
# ============================================================================

class SemanticSearchError(RuntimeError):
    """Semantic search could not run (as opposed to running and finding nothing)"""


def get_query_embedding(text, max_retries=5):
    """Get embedding from Voyage API. Waits out rate limits; raises instead of returning None."""
    import time
    if not VOYAGE_API_KEY:
        raise SemanticSearchError("VOYAGE_API_KEY not set")
    for attempt in range(max_retries):
        try:
            response = requests.post(
                "https://api.voyageai.com/v1/embeddings",
                headers={"Authorization": f"Bearer {VOYAGE_API_KEY}", "Content-Type": "application/json"},
                json={"input": text, "model": "voyage-3-lite"},
                timeout=30
            )
        except requests.RequestException as e:
            raise SemanticSearchError(f"Voyage request failed: {e}") from e
        if response.status_code == 200:
            return response.json()['data'][0]['embedding']
        if response.status_code == 429 and attempt < max_retries - 1:
            # Free tier allows ~3 requests/minute
            time.sleep(20 * (attempt + 1))
            continue
        raise SemanticSearchError(f"Voyage returned {response.status_code}: {response.text[:100]}")


def search_semantic(query, limit=5):
    """Search using semantic similarity (pgvector). Raises SemanticSearchError if it can't run."""
    embedding = get_query_embedding(query)
    try:
        results = supabase.rpc(
            'search_interviews',
            {
                'query_embedding': embedding,
                'similarity_threshold': 0.3,
                'match_count': limit
            }
        ).execute()
    except Exception as e:
        raise SemanticSearchError(f"Supabase search failed: {e}") from e
    return results.data or []

# ============================================================================
# RETRIEVAL: KEYWORD SEARCH (FALLBACK)
# ============================================================================

# Question words and filler that would otherwise match organization names and titles
# (e.g. "the" matched every organization containing "the")
STOPWORDS = {
    'who', 'what', 'which', 'where', 'when', 'how', 'why', 'the', 'and', 'for', 'with', 'about',
    'any', 'are', 'can', 'could', 'does', 'did', 'has', 'have', 'our', 'their', 'this', 'that',
    'from', 'into', 'there', 'tell', 'find', 'give', 'list', 'show', 'talk', 'know', 'knows',
    'understand', 'understands', 'familiar', 'expert', 'experts', 'expertise', 'experience',
    'someone', 'people', 'anyone', 'products', 'product',
}


def query_keywords(query):
    """Lowercased content words of a query, punctuation stripped, stopwords removed"""
    import string
    words = (w.strip(string.punctuation) for w in query.lower().split())
    return [w for w in words if len(w) > 2 and w not in STOPWORDS]


def search_keyword(keywords, limit=5):
    """Fallback keyword search if semantic returns nothing"""
    import string

    results = supabase.table('interviews').select(
        'interview_id, expert_name, expert_organization, expert_title, '
        'functions_tier_1, commodity_l2, company_names, expert_seniority, regulations_certifications'
    ).execute()

    if not results.data:
        return []

    matches = []
    keyword_lower = [k.lower().strip(string.punctuation) for k in keywords if k.strip(string.punctuation)]

    for row in results.data:
        score = 0

        if row.get('functions_tier_1'):
            for func in row['functions_tier_1']:
                for kw in keyword_lower:
                    if kw in func.lower():
                        score += 6
                        break

        if row.get('commodity_l2'):
            for comm in row['commodity_l2']:
                if any(kw in comm.lower() for kw in keyword_lower):
                    score += 5

        if row.get('company_names'):
            for comp in row['company_names']:
                if any(kw in comp.lower() for kw in keyword_lower):
                    score += 5

        if row.get('regulations_certifications'):
            for reg in row['regulations_certifications']:
                if reg.lower() in keyword_lower:
                    score += 5

        if row.get('expert_organization'):
            org_lower = row['expert_organization'].lower()
            for kw in keyword_lower:
                if kw in org_lower:
                    score += 4

        if score > 0:
            matches.append((score, row))

    matches.sort(key=lambda x: x[0], reverse=True)
    return [m[1] for m in matches[:limit]]

# ============================================================================
# HYBRID SEARCH
# ============================================================================

def search_experts(query, limit=5, fallback_on_error=True):
    """
    Hybrid search: semantic (primary) + keyword (fallback).

    Returns (results, source). source is 'semantic', 'keyword' (semantic ran but found
    nothing above the threshold) or 'keyword (semantic failed: ...)'. With
    fallback_on_error=False a semantic failure raises, so an evaluation can't silently
    end up measuring keyword search.
    """
    try:
        results = search_semantic(query, limit=limit)
        if results:
            return results, 'semantic'
        source = 'keyword'
    except SemanticSearchError as e:
        if not fallback_on_error:
            raise
        source = f'keyword (semantic failed: {str(e)[:80]})'

    return search_keyword(query_keywords(query), limit=limit), source

# ============================================================================
# FORMATTING & SYNTHESIS
# ============================================================================

RAG_SYSTEM_PROMPT = """You are an expert advisor with deep knowledge of commodity markets,
business functions, and expert networks. You answer questions about expert insights based on
interview data from your database.

When answering:
1. Cite specific experts and their insights
2. Synthesize patterns across experts
3. Highlight agreements and disagreements
4. Be specific about commodities, functions, and business contexts
5. Note confidence levels based on number of corroborating experts
6. Ground claims in what the experts actually said in the interview notes; say when the notes
   don't cover something rather than filling the gap
7. Refer to experts by name (or "the expert"). Their pronouns are unknown, so never use
   he/she/his/her for them"""

EVIDENCE_CHARS = 300  # quotes are trimmed to keep the context (and cost) bounded


def fetch_research_context(interview_ids):
    """interview_id -> {research_context, regulations_certifications} (one query; the
    semantic-search RPC returns neither)"""
    interview_ids = list(interview_ids)
    if not interview_ids:
        return {}
    rows = supabase.table('interviews').select(
        'interview_id, regulations_certifications, research_context:extraction_jsonb->research_context'
    ).in_('interview_id', interview_ids).execute().data
    return {r['interview_id']: r for r in rows}


def _trim(text):
    text = str(text or '').strip().strip('"').strip()
    return text if len(text) <= EVIDENCE_CHARS else text[:EVIDENCE_CHARS].rstrip() + '…'


def format_interview_notes(rc):
    """Render the substantive parts of an interview's research_context as markdown.
    service_level_feedback is left out: it's about the expert-network service, not the topic."""
    lines = []
    if rc.get('key_insights'):
        lines.append(f"**Interview summary:** {rc['key_insights']}")

    sections = [
        ('client_demand_insights', 'insight', 'Client needs'),
        ('competitive_landscape', 'observation', 'Market & competitive landscape'),
        ('use_cases_problems', 'use_case', 'Use cases & problems'),
    ]
    for key, field, title in sections:
        items = [i for i in rc.get(key) or [] if i.get(field)]
        if items:
            lines.append(f"**{title}:**")
            for item in items:
                evidence = f' (evidence: "{_trim(item["evidence"])}")' if item.get('evidence') else ''
                lines.append(f"- {item[field]}{evidence}")

    hypotheses = (rc.get('hypothesis_validation') or {}).get('hypotheses_tested') or []
    if hypotheses:
        lines.append("**Hypotheses tested:**")
        for h in hypotheses:
            evidence = f' (evidence: "{_trim(h["evidence"])}")' if h.get('evidence') else ''
            lines.append(f"- {h.get('hypothesis')}: **{h.get('validation', 'unclear')}**{evidence}")

    return "\n".join(lines)


def build_user_prompt(question, experts):
    """The user turn for every answer (agent, eval, demo app) - one copy so they can't drift"""
    return f"""Based on the following expert insights from our database,
please answer this question: {question}

{format_context(experts)}

Provide a comprehensive answer that synthesizes insights from the experts above.
Refer to each expert by name or as "the expert", and use they/them for them; the notes may
say "he" or "his" but the experts' pronouns are unknown."""


def format_context(experts):
    """Format expert profiles plus their interview notes for Claude context"""
    if not experts:
        return "No relevant experts found in database."

    notes = fetch_research_context(e.get('interview_id') for e in experts if e.get('interview_id'))

    context = "## Retrieved Expert Insights\n\n"
    for i, expert in enumerate(experts, 1):
        context += f"### Expert {i}: {expert.get('expert_name', 'Unknown')}\n"
        context += f"- **Organization:** {expert.get('expert_organization', 'N/A')}\n"
        context += f"- **Title:** {expert.get('expert_title', 'N/A')}\n"

        if expert.get('functions_tier_1'):
            context += f"- **Functions:** {', '.join(expert['functions_tier_1'])}\n"
        if expert.get('commodity_l2'):
            context += f"- **Commodities:** {', '.join(expert['commodity_l2'])}\n"
        extra = notes.get(expert.get('interview_id')) or {}
        regs = expert.get('regulations_certifications') or extra.get('regulations_certifications')
        if regs:
            context += f"- **Regulations & certifications:** {', '.join(regs)}\n"

        rc = extra.get('research_context')
        if rc:
            context += "\n" + format_interview_notes(rc) + "\n"

        context += "\n"

    return context

def answer_question(question, search_limit=5):
    """Answer question using hybrid RAG"""
    print(f"\n🔍 Question: {question}\n")

    # Search for relevant experts
    experts, source = search_experts(question, limit=search_limit)
    print(f"  Search: {source}, {len(experts)} experts")

    if not experts:
        print("⚠️  No relevant experts found")
        return None

    # Generate answer with Claude (context is built inside build_user_prompt)
    print("Generating answer...\n")
    message = claude.messages.create(
        model="claude-opus-4-5-20251101",
        max_tokens=1024,
        system=RAG_SYSTEM_PROMPT,
        messages=[
            {
                "role": "user",
                "content": build_user_prompt(question, experts)
            }
        ]
    )

    answer = message.content[0].text

    # Format output
    print(f"✅ Answer:\n")
    print(answer)
    print(f"\n📌 Sources: {len(experts)} experts")
    for expert in experts:
        org = expert.get('expert_organization', 'Unknown')
        print(f"   • {expert.get('expert_name')} ({org})")

    return answer

def chat_mode():
    """Interactive chat with the hybrid RAG agent"""
    print("\n" + "="*60)
    print("Expert Database RAG Agent (Semantic + Keyword Search)")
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
