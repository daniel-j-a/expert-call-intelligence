#!/usr/bin/env python3
"""
Claim extraction (spec v0.2 section 4.3, Tier 1 profile section 14).

Turns one transcript into a list of claims: kind, falsifiability, horizon (stated or inferred),
quantity, polarity and taxonomy tags chosen from a fixed list. Also classifies the call as an
expert call or a discovery call. Every tag is validated against the taxonomy; an invented tag
marks the result invalid (fail closed) instead of being dropped silently.

Tier 1 differences from the spec: no sanitisation stage (internal only), whole transcript in
one call instead of chunks, tags limited to commodity L1/L2, regulations, functions, thematics
and value-chain stages (L3 sub-products come later with taxonomy_nodes).

Usage:
  python3 scripts/extract_claims.py synthetic          # SYN001-SYN004
  python3 scripts/extract_claims.py subject            # EX001-EX004, the subject-matter calls
  python3 scripts/extract_claims.py all                # every real transcript + synthetic
  python3 scripts/extract_claims.py EX002 SYN003 ...   # specific ids
  add --force to re-extract ids that already have output

Output: pilot/claims/<id>.json. Cost: about $0.005-0.01 per transcript on Haiku 5.5.
"""

import json
import re
import sys
from datetime import date
from pathlib import Path

from llm import MODEL, cost_usd, forced_tool_call

PROMPT_VERSION = "extraction@v3-tier1.3"
ROOT = Path(__file__).resolve().parent.parent
BRONZE = ROOT / "bronze" / "raw"
SYNTH = ROOT / "synthetic" / "transcripts"
OUT = ROOT / "pilot" / "claims"

# ---------------------------------------------------------------------------
# Controlled vocabulary
# ---------------------------------------------------------------------------

FUNCTIONS = ['Procurement & Sourcing', 'Strategy & M&A', 'R&D & Product Development',
             'Regulatory & Compliance', 'Technology & Innovation',
             'Trading & Commercial', 'Operations', 'Finance']
THEMATICS = ['Climate & ESG', 'Regulation & Policy', 'Geopolitics & Trade', 'Capital Markets']
VALUE_CHAIN = ['Primary Production', 'Primary Processing', 'Secondary Processing',
               'Trading & Distribution', 'End Product Manufacturing', 'Retail / Food Service']
REGULATIONS = ['EUDR', 'RSPO', 'MSPO', 'ISCC']


def taxonomy_tags():
    """Every tag id the model may use, e.g. 'commodity:Oilseeds > Palm Oil'"""
    tax = json.loads((ROOT / "commodity_taxonomy.json").read_text())["taxonomy"]
    tags = []
    for l1, l2s in tax.items():
        tags.append(f"commodity:{l1}")
        for l2 in l2s:
            if l2.startswith("All ") or l2 == "Organic":
                continue
            tags.append(f"commodity:{l1} > {l2}")
    tags += [f"regulation:{r}" for r in REGULATIONS]
    tags += [f"function:{f}" for f in FUNCTIONS]
    tags += [f"thematic:{t}" for t in THEMATICS]
    tags += [f"value_chain:{v}" for v in VALUE_CHAIN]
    return tags


ALLOWED_TAGS = taxonomy_tags()
ALLOWED_SET = set(ALLOWED_TAGS)

# ---------------------------------------------------------------------------
# Prompt (spec extraction@v3, adapted)
# ---------------------------------------------------------------------------

SYSTEM = """You extract structured claims from expert interview transcripts for a specialist
intelligence firm covering agricultural and soft commodity value chains.

First, CLASSIFY THE CALL by what the conversation is about:
- expert: the interviewee shares knowledge of a commodity, market, supply chain or regulation.
  This includes people who BUY or SELL a commodity (procurement, sourcing, trading,
  manufacturing): their first-hand market view is expertise.
- discovery: the conversation is mainly about how the interviewee buys or uses EXPERT NETWORKS
  or research services (consultants, investors, bankers evaluating such services). A commodity
  they mention as a project interest is not expertise.
- other: neither.

A CLAIM is a single, self-contained statement of substance made by the INTERVIEWEE. Extract
only interviewee turns. Ignore interviewer questions, pleasantries, scheduling, and
meta-discussion about the call itself. Extract claims from discovery calls too (about the
interviewee's market, needs and practices).

For each claim:

1. RESTATE it neutrally in your own words, in English, in one or two sentences, whatever the
   language of the call. Make it stand alone: a reader with no access to the transcript must
   understand it. Resolve pronouns and references. Do not copy the speaker's phrasing.

2. CLASSIFY kind:
   - fact: verifiable statement about the past or present
   - estimate: a quantitative judgement about a value not directly observable. An approximate
     figure about the present ("about 40%", "roughly 15 percent") is an estimate, not a fact
   - forecast: a statement about a future state
   - mechanism: a causal explanation of why something happens
   - opinion: normative or preference statement

3. FALSIFIABILITY. Mark is_falsifiable true only if the claim predicts something that has
   NOT happened yet at the call date, and a specific later observation could show it wrong.
   - Falsifiable: a forecast with a number and a date; a forecast of a specific event; a
     directional call with a timeframe ("output will fall in 2026").
   - NOT falsifiable, even with precise numbers: current prices, spreads, premiums, costs,
     areas, volumes, shares or capacities; anything that already happened ("came on stream
     last year", "was a record 20.2 Mt in 2025"); trends without a threshold ("growth will be
     slow", "players increasingly process locally"); "margins will stay under pressure".
     These are facts, estimates or opinions: is_falsifiable false.
   - When one sentence mixes a present figure with an outlook ("output was 49 Mt last year
     and will fall this year"), extract them as SEPARATE claims: the present figure (not
     falsifiable) and the outlook (falsifiable if it meets the rule above).
   - A claim marked falsifiable must have kind "forecast".
   Be strict. A ledger of vague or present-tense claims is worthless.

4. HORIZON. EVERY falsifiable claim gets horizon_start and horizon_end (YYYY-MM-DD, relative
   to the call date). horizon_end is the date by which the claim should have resolved.
   - "stated": the speaker named the timeframe, including a year, quarter, season or period
     ("in 2026", "by Q2", "this campaign", "through the third quarter").
   - "inferred": the speaker gave no timeframe. Infer one conservatively; if context gives no
     clue, use 12 months after the call.
   Never present an inferred horizon as stated. Non-falsifiable claims: all three null.

5. QUANTITY. Extract value, unit and basis where stated. Never invent a number. Never convert
   units: record what was said.

6. POLARITY. assertive (stated as known), hedged (qualified: "I'd guess", "roughly"),
   speculative (explicitly uncertain: "it wouldn't surprise me if").

7. TAGS. Assign tag ids from the <tags> list ONLY, copied exactly. Weight each 0-1 by
   centrality to the claim. If a needed concept has no tag, add it to "unmapped_concepts" as
   free text. NEVER invent a tag id. NEVER approximate one that looks close.

8. VERBATIM. Include a supporting excerpt ONLY when the exact wording carries meaning your
   paraphrase would lose: a specific hedge, a term of art, a striking formulation. Maximum
   25 words, in the original language. Default to null.

WHAT NOT TO DO
- Do not merge two distinct assertions into one claim.
- Do not split one assertion across two claims.
- Claims about the speaker's own employer's confidential position: set sensitivity
  "restricted" instead of "standard".
- Do not smooth away disagreement or uncertainty. Hedges are signal, not noise.

Record the result with the record_claims tool."""

CLAIM_SCHEMA = {
    "type": "object",
    "properties": {
        "claim_text": {"type": "string"},
        "verbatim_span": {"type": ["string", "null"]},
        "kind": {"type": "string", "enum": ["fact", "estimate", "forecast", "mechanism", "opinion"]},
        "is_falsifiable": {"type": "boolean"},
        "polarity": {"type": "string", "enum": ["assertive", "hedged", "speculative"]},
        "stated_confidence": {"type": ["string", "null"]},
        "subject_entity": {"type": "string"},
        "quantity": {
            "type": ["object", "null"],
            "properties": {"value": {"type": ["number", "null"]}, "unit": {"type": ["string", "null"]},
                           "basis": {"type": ["string", "null"]}},
        },
        "horizon_start": {"type": ["string", "null"]},
        "horizon_end": {"type": ["string", "null"]},
        "horizon_source": {"type": ["string", "null"], "enum": ["stated", "inferred", None]},
        "sensitivity": {"type": "string", "enum": ["standard", "restricted"]},
        "tags": {
            "type": "array",
            "items": {"type": "object",
                      "properties": {"id": {"type": "string"}, "weight": {"type": "number"}},
                      "required": ["id", "weight"]},
        },
        "extraction_confidence": {"type": "number"},
    },
    "required": ["claim_text", "kind", "is_falsifiable", "polarity", "subject_entity",
                 "horizon_source", "horizon_start", "horizon_end", "sensitivity", "tags",
                 "extraction_confidence"],
}

TOOL = {
    "name": "record_claims",
    "description": "Record the call classification and every claim extracted from the transcript.",
    "input_schema": {
        "type": "object",
        "properties": {
            "call_type": {"type": "string", "enum": ["expert", "discovery", "other"]},
            "call_type_reason": {"type": "string"},
            "language": {"type": "string", "description": "ISO 639-1 code of the interviewee's language"},
            "claims": {"type": "array", "items": CLAIM_SCHEMA},
            "unmapped_concepts": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["call_type", "call_type_reason", "language", "claims", "unmapped_concepts"],
    },
}

# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------

DATE_IN_NAME = re.compile(r"^EX\d+_\d+_(\d{6,8})_")


def call_date_from_name(name):
    """EX001_00001_07012026_... -> 2026-01-07; EX004_00005_012326_... -> 2026-01-23"""
    m = DATE_IN_NAME.match(name)
    if not m:
        return None
    d = m.group(1)
    try:
        if len(d) == 8:      # DDMMYYYY
            return date(int(d[4:]), int(d[2:4]), int(d[:2])).isoformat()
        return date(2000 + int(d[4:]), int(d[:2]), int(d[2:4])).isoformat()   # MMDDYY
    except ValueError:
        return None


def transcripts():
    """id -> {path, call_date, is_synthetic}"""
    items = {}
    for p in sorted(BRONZE.glob("EX*.txt")):
        tid = p.name.split("_")[0]
        items[tid] = {"path": p, "call_date": call_date_from_name(p.name), "is_synthetic": False}
    plans = json.loads((ROOT / "synthetic" / "plans.json").read_text())["transcripts"]
    for plan in plans:
        p = SYNTH / f"{plan['id']}.txt"
        if p.exists():
            items[plan["id"]] = {"path": p, "call_date": plan["call_date"], "is_synthetic": True}
    return items


# ---------------------------------------------------------------------------
# Extraction + validation
# ---------------------------------------------------------------------------

def _valid_date(s):
    try:
        return bool(s) and date.fromisoformat(s) is not None
    except ValueError:
        return False


def validate(result):
    """Problems that make the extraction unfit to write without review (fail closed)"""
    problems = []
    for i, c in enumerate(result.get("claims", [])):
        bad = [t["id"] for t in c.get("tags", []) if t["id"] not in ALLOWED_SET]
        if bad:
            problems.append(f"claim {i}: invented tags {bad}")
        if c.get("is_falsifiable"):
            if c.get("kind") != "forecast":
                problems.append(f"claim {i}: falsifiable but kind is {c.get('kind')}")
            if c.get("horizon_source") not in ("stated", "inferred"):
                problems.append(f"claim {i}: falsifiable without horizon_source")
            if not _valid_date(c.get("horizon_end")):
                problems.append(f"claim {i}: falsifiable without a valid horizon_end")
        elif c.get("horizon_source") or c.get("horizon_end"):
            problems.append(f"claim {i}: horizon on a non-falsifiable claim")
    return problems


def extract(tid, item):
    text = item["path"].read_text()
    when = item["call_date"] or "unknown (treat timeframes as relative to late 2026)"
    user = (f"Call date: {when}\n\n<tags>\n" + "\n".join(ALLOWED_TAGS) + "\n</tags>\n\n"
            f"<transcript>\n{text}\n</transcript>")
    result, usage = forced_tool_call(TOOL, user, system=SYSTEM, max_tokens=16000)
    problems = validate(result)
    return {
        "id": tid,
        "is_synthetic": item["is_synthetic"],
        "call_date": item["call_date"],
        "source_file": item["path"].name,
        "model": MODEL,
        "prompt_version": PROMPT_VERSION,
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "cost_usd": round(cost_usd(usage), 6),
        "valid": not problems,
        "problems": problems,
        "result": result,
    }


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    force = "--force" in sys.argv
    items = transcripts()
    if not args:
        print(__doc__)
        return
    ids = []
    for a in args:
        if a == "synthetic":
            ids += [k for k, v in items.items() if v["is_synthetic"]]
        elif a == "subject":
            ids += ["EX001", "EX002", "EX003", "EX004"]
        elif a == "all":
            ids += list(items)
        elif a in items:
            ids.append(a)
        else:
            sys.exit(f"Unknown transcript id: {a}")
    OUT.mkdir(parents=True, exist_ok=True)
    total = 0.0
    for tid in dict.fromkeys(ids):
        out = OUT / f"{tid}.json"
        if out.exists() and not force:
            print(f"{tid}: already extracted, skipped (use --force)")
            continue
        try:
            rec = extract(tid, items[tid])
        except Exception as e:  # one bad transcript must not stop the batch; record why
            print(f"{tid}: FAILED - {e}")
            continue
        out.write_text(json.dumps(rec, indent=2, ensure_ascii=False))
        total += rec["cost_usd"]
        claims = rec["result"]["claims"]
        fals = sum(c["is_falsifiable"] for c in claims)
        print(f"{tid}: {rec['result']['call_type']:9s} {len(claims):3d} claims, {fals:2d} falsifiable, "
              f"{'valid' if rec['valid'] else 'INVALID: ' + '; '.join(rec['problems'][:3])}  "
              f"(${rec['cost_usd']:.4f})")
    print(f"Total cost: ${total:.4f}")


if __name__ == "__main__":
    main()
