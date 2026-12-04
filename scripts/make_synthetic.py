#!/usr/bin/env python3
"""
Generate synthetic test transcripts from synthetic/plans.json (spec v0.2 section 7.5).

Each plan lists planted claims. Haiku writes a realistic call that contains every one of
them, then a second Haiku call checks that each planted claim really made it into the text
(the answer key is only valid for claims that are present).

Output: synthetic/transcripts/SYN00x.txt and synthetic/transcripts/SYN00x.check.json
Cost: about $0.01-0.02 per transcript on Haiku 5.5.

Usage: python3 scripts/make_synthetic.py [SYN001 ...]   (default: all plans not yet generated)
"""

import json
import sys
from pathlib import Path

from llm import client, MODEL, cost_usd, forced_tool_call

ROOT = Path(__file__).resolve().parent.parent
PLANS = ROOT / "synthetic" / "plans.json"
OUT = ROOT / "synthetic" / "transcripts"

WRITE_PROMPT = """Write a realistic transcript of a recorded expert-network call, for use as test data.

Call date: {call_date}
Language of the whole transcript: {language}
Interviewee: {expert}
Interviewer: {analyst}
Topic: {topic}

The interviewee must make EVERY one of these statements during the call, in their own natural
spoken words (paraphrase freely, keep every number, date, threshold and hedge exactly as given):
{planted}

Rules:
- About 2,500-3,500 words. Speaker labels on every turn, e.g. "Sophie:" / "Harun:".
- Spoken style: some filler, interruptions, small talk at the start, the interviewer asking questions.
- Spread the statements through the call; don't list them back to back.
- Don't add any OTHER forecasts, numbers, percentages or dates beyond those above. Background
  colour and questions are fine.
- All people and companies are fictional. Don't name real companies.
- Output only the transcript text.
{style_notes}"""

CHECK_TOOL = {
    "name": "record_presence",
    "description": "Record, for each planted statement, whether the transcript contains it.",
    "input_schema": {
        "type": "object",
        "properties": {
            "results": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "present": {"type": "boolean"},
                        "faithful": {"type": "boolean",
                                     "description": "Numbers, dates, thresholds and hedges preserved"},
                        "quote": {"type": "string", "description": "Shortest supporting excerpt, or empty"},
                    },
                    "required": ["id", "present", "faithful", "quote"],
                },
            }
        },
        "required": ["results"],
    },
}


def generate(plan):
    planted = "\n".join(f"- [{p['id']}] {p['text']}" for p in plan["planted"])
    # Streamed with a hard timeout: a long non-streamed generation once hung for 10+ minutes
    with client().with_options(timeout=300, max_retries=1).messages.stream(
        model=MODEL,
        max_tokens=8000,
        messages=[{"role": "user", "content": WRITE_PROMPT.format(
            planted=planted,
            style_notes=("Also: " + plan["style_notes"]) if plan.get("style_notes") else "",
            **{k: v for k, v in plan.items() if k not in ("planted", "style_notes")})}],
    ) as stream:
        resp = stream.get_final_message()
    if resp.stop_reason != "end_turn":
        raise RuntimeError(f"{plan['id']}: generation stopped with {resp.stop_reason}")
    text = next(b.text for b in resp.content if b.type == "text")
    header = (f"[SYNTHETIC TEST TRANSCRIPT - fictional people and companies]\n"
              f"ID: {plan['id']} | Date: {plan['call_date']} | Language: {plan['language']}\n\n")
    return header + text.strip() + "\n", cost_usd(resp.usage)


def check(plan, text):
    planted = "\n".join(f"[{p['id']}] {p['text']}" for p in plan["planted"])
    result, usage = forced_tool_call(
        CHECK_TOOL,
        f"Transcript:\n<transcript>\n{text}\n</transcript>\n\nPlanted statements:\n{planted}\n\n"
        "For each planted statement, say whether the interviewee makes it in the transcript, and "
        "whether its numbers, dates, thresholds and hedges are preserved.",
        max_tokens=3000,
    )
    return result["results"], cost_usd(usage)


def main():
    plans = json.loads(PLANS.read_text())["transcripts"]
    wanted = set(sys.argv[1:])
    OUT.mkdir(parents=True, exist_ok=True)
    total = 0.0
    for plan in plans:
        if wanted and plan["id"] not in wanted:
            continue
        txt_path = OUT / f"{plan['id']}.txt"
        if not wanted and txt_path.exists():
            print(f"{plan['id']}: exists, skipped")
            continue
        text, c1 = generate(plan)
        txt_path.write_text(text)
        results, c2 = check(plan, text)
        (OUT / f"{plan['id']}.check.json").write_text(json.dumps(results, indent=2, ensure_ascii=False))
        total += c1 + c2
        # Only a missing claim invalidates the answer key; "unfaithful" is advisory - the checker
        # flags added nuance too, so those are listed for a human look, not dropped.
        missing = [r["id"] for r in results if not r["present"]]
        altered = [r["id"] for r in results if r["present"] and not r["faithful"]]
        print(f"{plan['id']}: {len(text.split())} words, {len(results)} planted, "
              f"missing: {missing or 'none'}, check wording: {altered or 'none'}  (${c1 + c2:.4f})")
    print(f"Total cost: ${total:.4f}")


if __name__ == "__main__":
    main()
