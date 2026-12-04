#!/usr/bin/env python3
"""
RAG Evaluation Framework

Tests retrieval quality, answer relevance, and citation accuracy.
Generates a report with metrics and recommendations.


Usage:
    python3 scripts/eval_rag.py                    # full run: retrieval + Claude answers + judge (costs Anthropic credits)
    python3 scripts/eval_rag.py --retrieval-only   # retrieval metrics only, no Anthropic calls
"""

import os
import re
import sys
from anthropic import Anthropic
from supabase import create_client
from rag_hybrid import RAG_SYSTEM_PROMPT, search_experts, build_user_prompt

RETRIEVAL_ONLY = '--retrieval-only' in sys.argv

# Setup
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY")
ANTHROPIC_WORKSPACE_ID = os.environ.get("ANTHROPIC_WORKSPACE_ID")
from llm import load_env  # noqa: E402
load_env()
SUPABASE_URL = os.environ.get("SUPABASE_URL", "")
SUPABASE_KEY = os.environ.get("SUPABASE_PUBLISHABLE_KEY", "")

if not ANTHROPIC_API_KEY and not RETRIEVAL_ONLY:
    raise ValueError("ANTHROPIC_API_KEY not set")

supabase = create_client(SUPABASE_URL, SUPABASE_KEY)
claude = Anthropic(
    api_key=ANTHROPIC_API_KEY,
    default_headers={"anthropic-workspace-id": ANTHROPIC_WORKSPACE_ID} if ANTHROPIC_WORKSPACE_ID else {}
)

# ============================================================================
# TEST CASES (Ground Truth)
# ============================================================================

# Ground truth is defined by rules over the validated (human-reviewed) tags, not by
# hand-picked names, so expectations can't drift toward whatever retrieval returns.
# An expert is relevant if any listed column contains any listed value.
# Strategy & M&A is left out: 19 of 21 experts carry it, so it can't discriminate.
TEST_CASES = [
    {"query": "Which experts know the palm oil supply chain?",
     "rule": {"commodity_l2": ["Palm Oil", "Palm Kernel"]}},
    {"query": "Who can talk about coconut oil?",
     "rule": {"commodity_l2": ["Coconut Oil"]}},
    {"query": "Experts on cocoa and cocoa products",
     "rule": {"commodity_l2": ["Cocoa"], "commodity_l1": ["Cocoa"]}},
    {"query": "Who understands the EUDR deforestation regulation?",
     "rule": {"regulations_certifications": ["EUDR"]}},
    {"query": "Experts familiar with RSPO certified sustainable palm oil",
     "rule": {"regulations_certifications": ["RSPO"]}},
    {"query": "procurement and sourcing experts",
     "rule": {"functions_tier_1": ["Procurement & Sourcing"]}},
    {"query": "regulatory and compliance expertise",
     "rule": {"functions_tier_1": ["Regulatory & Compliance"]}},
]

# Fixed before the first run on the validated data (2026-11-24). Don't loosen after seeing results.
RETRIEVAL_K = 5
PASS_CRITERIA = {"recall_at_k": 0.8, "citation_accuracy": 0.8, "answer_quality": 3}

def expected_experts_for(rule):
    """Experts whose validated tags match the rule"""
    columns = ', '.join(['expert_name'] + list(rule))
    rows = supabase.table('interviews').select(columns).execute().data
    return {
        r['expert_name'] for r in rows
        if any(set(r.get(col) or []) & set(values) for col, values in rule.items())
    }

# ============================================================================
# RETRIEVAL EVALUATION
# ============================================================================

# Retrieval lives in rag_hybrid.search_experts so the evaluation measures exactly what
# the agent runs. Called with fallback_on_error=False: if semantic search can't run
# (e.g. Voyage rate limit after retries) the run stops instead of quietly scoring
# keyword results. Earlier runs did exactly that on 429s.

def evaluate_retrieval(results, test_case):
    """Calculate precision, recall, F1 score"""
    expected_experts = set(test_case.get("expected_experts", {}).keys())
    retrieved_names = {r['expert_name'] for r in results}

    if not expected_experts and not retrieved_names:
        return {"precision": 1.0, "recall": 1.0, "f1": 1.0, "status": "pass"}

    true_positives = retrieved_names & expected_experts
    false_positives = retrieved_names - expected_experts
    false_negatives = expected_experts - retrieved_names

    precision = len(true_positives) / len(retrieved_names) if retrieved_names else 0
    # Recall@k: share of the relevant experts that k results could possibly hold
    recall = len(true_positives) / min(RETRIEVAL_K, len(expected_experts)) if expected_experts else 0
    f1 = 2 * (precision * recall) / (precision + recall) if precision + recall > 0 else 0

    status = "pass" if recall >= PASS_CRITERIA["recall_at_k"] else "fail"

    return {
        "precision": round(precision, 2),
        "recall": round(recall, 2),
        "f1": round(f1, 2),
        "true_positives": list(true_positives),
        "false_negatives": list(false_negatives),
        "status": status
    }

# ============================================================================
# ANSWER QUALITY EVALUATION
# ============================================================================

def load_known_expert_names():
    """Every expert name in the database, used to detect citations in an answer"""
    rows = supabase.table('interviews').select('expert_name').execute().data
    return {r['expert_name'] for r in rows if r.get('expert_name')}

KNOWN_EXPERT_NAMES = load_known_expert_names()

def extract_expert_names(text):
    """Expert names from the database that appear in the answer text"""
    return {name for name in KNOWN_EXPERT_NAMES if name in text}

def generate_answer(query, experts):
    """Real RAG answer: Claude synthesizes from the retrieved experts (same path as rag_hybrid.py)"""
    message = claude.messages.create(
        model="claude-opus-4-5-20251101",
        max_tokens=1024,
        system=RAG_SYSTEM_PROMPT,
        messages=[{
            "role": "user",
            "content": build_user_prompt(query, experts)
        }]
    )
    return message.content[0].text

def evaluate_citations(answer, results):
    """Check if cited experts are actually in the sources"""
    mentioned_experts = extract_expert_names(answer)
    source_experts = {r['expert_name'] for r in results}

    if not mentioned_experts:
        return {"accuracy": 0.5, "status": "warn", "reason": "No experts cited"}

    correct_citations = mentioned_experts & source_experts
    accuracy = len(correct_citations) / len(mentioned_experts) if mentioned_experts else 0

    status = "pass" if accuracy >= 0.8 else "fail" if accuracy < 0.5 else "warn"

    return {
        "accuracy": round(accuracy, 2),
        "mentioned": list(mentioned_experts),
        "correct": list(correct_citations),
        "incorrect": list(mentioned_experts - source_experts),
        "status": status
    }

def score_answer_with_claude(query, answer, results):
    """Use Claude to evaluate its own answer quality"""
    sources_text = "\n".join([
        f"- {r['expert_name']} ({r['expert_organization']})"
        for r in results[:3]
    ])

    evaluation_prompt = f"""
    Evaluate this RAG answer on a scale of 1-5:

    Query: {query}

    Answer: {answer}

    Sources Used: {sources_text}

    Scoring:
    5 = Excellent - Specific, well-sourced, actionable, cites experts
    4 = Good - Addresses query, mostly accurate, some citations
    3 = Adequate - Addresses query but lacks specificity
    2 = Poor - Partially relevant, few citations
    1 = Bad - Irrelevant or incorrect

    Respond with ONLY a number 1-5, no explanation.
    """

    try:
        response = claude.messages.create(
            model="claude-opus-4-5-20251101",
            max_tokens=10,
            messages=[{"role": "user", "content": evaluation_prompt}]
        )
        score_text = response.content[0].text.strip()
        score = int(re.search(r'\d', score_text).group()) if re.search(r'\d', score_text) else 3
        return min(5, max(1, score))
    except Exception as e:
        raise RuntimeError(f"Answer scoring failed: {e}") from e

# ============================================================================
# EVALUATION RUNNER
# ============================================================================

def run_evaluation_suite():
    """Run all tests and generate report"""
    print("\n" + "="*70)
    print("RAG EVALUATION SUITE")
    print("="*70 + "\n")

    results_summary = []
    metrics = {
        "retrieval_f1_scores": [],
        "answer_quality_scores": [],
        "citation_accuracies": [],
        "pass_count": 0,
        "total_tests": len(TEST_CASES)
    }

    for i, test_case in enumerate(TEST_CASES, 1):
        query = test_case["query"]
        print(f"Test {i}/{len(TEST_CASES)}: {query}")

        # 0. Ground truth from the rule, before looking at any retrieval output
        test_case["expected_experts"] = {name: True for name in expected_experts_for(test_case["rule"])}
        print(f"  {len(test_case['expected_experts'])} relevant experts by rule {test_case['rule']}")

        # 1. Search - same hybrid retrieval the RAG agent uses; raises if semantic can't run
        search_results, search_source = search_experts(query, limit=RETRIEVAL_K, fallback_on_error=False)
        print(f"  Search: {search_source}")

        # 2. Evaluate retrieval
        retrieval_eval = evaluate_retrieval(search_results, test_case)

        if RETRIEVAL_ONLY:
            # No Anthropic calls: judge on retrieval alone
            citation_eval = {"accuracy": None}
            answer_quality = None
            overall_status = "PASS" if retrieval_eval["recall"] >= PASS_CRITERIA["recall_at_k"] else "FAIL"
        else:
            # 3. Generate the real RAG answer and score that, not a template
            answer = generate_answer(query, search_results)

            # 4. Evaluate citations against every expert name in the database
            citation_eval = evaluate_citations(answer, search_results)

            # 5. Score answer quality
            answer_quality = score_answer_with_claude(query, answer, search_results)

            overall_status = "PASS" if (
                retrieval_eval["recall"] >= PASS_CRITERIA["recall_at_k"] and
                citation_eval["accuracy"] >= PASS_CRITERIA["citation_accuracy"] and
                answer_quality >= PASS_CRITERIA["answer_quality"]
            ) else "FAIL"

        if overall_status == "PASS":
            metrics["pass_count"] += 1

        # Store results
        result = {
            "test_num": i,
            "query": query,
            "retrieval": retrieval_eval,
            "citations": citation_eval,
            "answer_quality": answer_quality,
            "search_source": search_source,
            "status": overall_status
        }
        results_summary.append(result)

        # Metrics tracking
        metrics["retrieval_f1_scores"].append(retrieval_eval["f1"])
        metrics["citation_accuracies"].append(citation_eval["accuracy"])
        metrics["answer_quality_scores"].append(answer_quality)

        # Print test result
        status_icon = "✓" if overall_status == "PASS" else "✗"
        line = f"  {status_icon} Recall@{RETRIEVAL_K}: {retrieval_eval['recall']} | Precision: {retrieval_eval['precision']}"
        if not RETRIEVAL_ONLY:
            line += f" | Answer Quality: {answer_quality}/5 | Citations: {citation_eval['accuracy']}"
        print(line)
        print()

    # Generate report
    print("="*70)
    print("EVALUATION REPORT")
    print("="*70 + "\n")

    avg_f1 = sum(metrics["retrieval_f1_scores"]) / len(metrics["retrieval_f1_scores"])
    if RETRIEVAL_ONLY:
        avg_quality = avg_citations = None
    else:
        avg_quality = sum(metrics["answer_quality_scores"]) / len(metrics["answer_quality_scores"])
        avg_citations = sum(metrics["citation_accuracies"]) / len(metrics["citation_accuracies"])
    pass_rate = metrics["pass_count"] / metrics["total_tests"]

    print(f"SUMMARY METRICS:{' (RETRIEVAL ONLY - pass = recall criterion alone)' if RETRIEVAL_ONLY else ''}")
    print(f"  Pass Rate: {metrics['pass_count']}/{metrics['total_tests']} ({pass_rate*100:.0f}%)")
    avg_recall = sum(r['retrieval']['recall'] for r in results_summary) / len(results_summary)
    avg_precision = sum(r['retrieval']['precision'] for r in results_summary) / len(results_summary)
    print(f"  Pass criteria (fixed pre-run): {PASS_CRITERIA}")
    print(f"  Avg Recall@{RETRIEVAL_K}: {avg_recall:.2f}")
    print(f"  Avg Precision@{RETRIEVAL_K}: {avg_precision:.2f}")
    print(f"  Avg Retrieval F1: {avg_f1:.2f}")
    if not RETRIEVAL_ONLY:
        print(f"  Avg Answer Quality: {avg_quality:.1f}/5")
        print(f"  Avg Citation Accuracy: {avg_citations:.0%}")
    sources = {r['search_source'] for r in results_summary}
    print(f"  Search path used: {', '.join(sorted(sources))}")
    print()

    print("DETAILED RESULTS:")
    for result in results_summary:
        print(f"\nTest {result['test_num']}: {result['query']}")
        print(f"  Status: {result['status']}  (search: {result['search_source']})")
        print(f"  Retrieval F1: {result['retrieval']['f1']} "
              f"(P: {result['retrieval']['precision']}, R: {result['retrieval']['recall']})")
        if result['retrieval']['false_negatives']:
            print(f"    Missed: {', '.join(result['retrieval']['false_negatives'])}")
        if RETRIEVAL_ONLY:
            continue
        print(f"  Answer Quality: {result['answer_quality']}/5")
        print(f"  Citation Accuracy: {result['citations']['accuracy']:.0%}")
        if result['citations'].get('incorrect'):
            print(f"    Incorrectly cited: {', '.join(result['citations']['incorrect'])}")

    print("\n" + "="*70)
    print("RECOMMENDATIONS:")
    print("="*70)

    if pass_rate < 0.7:
        print("  ⚠ Consider improving keyword search or test case expectations")
    if avg_f1 < 0.7:
        print("  ⚠ Retrieval F1 is low - may need better search or more experts")
    if avg_quality is not None and avg_quality < 3:
        print("  ⚠ Answer quality is poor - consider using semantic search")
    if avg_citations is not None and avg_citations < 0.8:
        print("  ⚠ Citation accuracy needs improvement - verify extraction data")

    if pass_rate >= 0.8 and avg_f1 >= 0.7:
        print("  ✓ RAG system is performing well - ready for scaling")
        print("  ✓ Consider deploying to Modal or expanding to all 21 experts")

    print()

if __name__ == '__main__':
    run_evaluation_suite()
