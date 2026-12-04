"""
Search and profile helpers shared by the Tier 1 code (pipeline, search, eval).

Moved out of the prototype modules (rag_hybrid.py, generate_embeddings.py) so Tier 1 no longer
imports them: those modules connect to the retired `interviews` table with the publishable key
when imported. Behaviour is unchanged; keys are read when called, not at import.
"""

import os

import requests


class SemanticSearchError(RuntimeError):
    """Semantic search could not run (as opposed to running and finding nothing)"""


def get_query_embedding(text, max_retries=5):
    """Get embedding from Voyage API. Waits out rate limits; raises instead of returning None."""
    import time
    VOYAGE_API_KEY = os.environ.get("VOYAGE_API_KEY", "")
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
