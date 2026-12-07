#!/usr/bin/env python3
"""
Automatic review: decide the queue items that don't need a person, and pre-check the rest.

Rules (no Claude calls, applied automatically):
  transcripts   a profile flag on a synthetic test call or a discovery call is expected
                (discovery calls aren't about commodities) -> accepted
  extraction    failed claim extraction on a discovery call: its claims aren't used -> accepted
  claims        a "forecast" from a discovery call isn't a market forecast -> kept as an
                ordinary claim, not scored (is_falsifiable false)
  disagreements confidence below 0.5, or either claim/transcript rejected -> false alarm

Forecast check (one Haiku call per claim, about $0.0005): reads the expert's words and says
whether the claim is a forecast someone outside could check from public data or news, and
whether the resolve-by date is what the expert said. Its verdict is written onto the queue item
("Auto-check: ...") so the reviewer sees it, and the Review queue can accept the safe ones in
bulk. With AUTO_REVIEW_JUDGE=apply (only after --eval agrees with people) it also decides:
  checkable, date stated by the expert and matching, confidence >= 0.8  -> accepted
  not checkable, confidence >= 0.8                                       -> not scored
Everything else stays for a person. Inferred dates are never confirmed automatically (spec C4).

Every automatic decision is recorded as reviewer "auto:<rule>", with what it changed, so it can
be undone from the Review queue (undo()).

Usage: python3 scripts/auto_review.py [--apply] [--judge] [--eval]
  (no flags)  show what the rules would do
  --apply     apply the rules
  --judge     run the forecast check on claims not yet checked (bills the Anthropic key)
  --recheck   with --judge: check every pending claim again
  --eval      compare the forecast check with the decisions people made
"""

import json
import os
import re
import sys
from datetime import datetime, timezone

from review_ops import BEFORE, UNDONE

LOW_LINK_CONFIDENCE = 0.5
JUDGE_MIN_CONFIDENCE = 0.8
JUDGE_VERSION = "forecast_check@v2"
AUTO = "auto:"
TAG = re.compile(r"Auto-check: (checkable|not_checkable|unsure) \((\d\.\d\d)\)")


def _now():
    return datetime.now(timezone.utc).isoformat()


def _note(rule, why, before):
    return f"{AUTO}{rule} · {why}{BEFORE}{json.dumps(before, default=str)}"


def _close(db, qid, state, rule, why, before):
    db.table("review_queue").update({"state": state, "assigned_to": AUTO + rule, "closed_at": _now(),
                                     "decision_note": _note(rule, why, before)}).eq("id", qid).execute()


def is_auto(item):
    return (item.get("assigned_to") or "").startswith(AUTO)


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------

def _load(db):
    from ops_data import _all
    queue = _all(db.table("review_queue").select("*").in_("state", ["pending", "in_review"]))
    trans = {t["id"]: t for t in _all(db.table("transcripts").select(
        "id,legacy_interview_id,is_synthetic,state,engagement_id"))}
    kinds = {g["id"]: g["kind"] for g in _all(db.table("engagements").select("id,kind"))}
    for t in trans.values():
        t["kind"] = kinds.get(t["engagement_id"])
    cids = [q["item_id"] for q in queue if q["item_type"] == "claim"]
    lids = [q["item_id"] for q in queue if q["item_type"] == "claim_link"]
    links = {}
    for i in range(0, len(lids), 100):
        for l in db.table("claim_links").select("id,from_claim_id,to_claim_id,confidence,review_state") \
                .in_("id", lids[i:i + 100]).execute().data:
            links[l["id"]] = l
    cids += [x for l in links.values() for x in (l["from_claim_id"], l["to_claim_id"])]
    claims = {}
    cids = list(set(cids))
    for i in range(0, len(cids), 100):
        for c in db.table("claims").select(
                "id,claim_text,verbatim_span,kind,is_falsifiable,polarity,stated_confidence,subject_entity,"
                "quantity_value,quantity_unit,horizon_start,horizon_end,horizon_source,observed_at,"
                "review_state,reviewed_by,reviewed_at,transcript_id").in_("id", cids[i:i + 100]).execute().data:
            claims[c["id"]] = c
    return queue, trans, claims, links


# ---------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------

def plan(db):
    """[(queue item, action, rule, why)] for every item a rule decides. Nothing is written."""
    queue, trans, claims, links = _load(db)
    out = []
    for q in queue:
        typ = q["item_type"]
        if UNDONE in (q.get("reason") or ""):
            continue
        if typ in ("transcript", "extraction"):
            t = trans.get(q["item_id"]) or {}
            if t.get("state") == "quarantined" or (q.get("reason") or "").startswith("Quarantined"):
                continue                                   # a broken file: a person fixes it
            if typ == "transcript" and t.get("is_synthetic"):
                out.append((q, "accept_transcript", "synthetic-flag", "flag on a synthetic test call"))
            elif t.get("kind") == "discovery":
                out.append((q, "accept_transcript", "discovery-flag",
                            "discovery call: no commodity content is expected" if typ == "transcript"
                            else "discovery call: its claims aren't used"))
        elif typ == "claim":
            c = claims.get(q["item_id"])
            t = trans.get((c or {}).get("transcript_id")) or {}
            if c and t.get("kind") == "discovery" and c["is_falsifiable"]:
                out.append((q, "not_scored", "discovery-claim", "said on a discovery call, not a market forecast"))
        elif typ == "claim_link":
            l = links.get(q["item_id"])
            if not l:
                continue
            a, b = claims.get(l["from_claim_id"]), claims.get(l["to_claim_id"])
            dead = [c for c in (a, b) if not c or c["review_state"] == "rejected"
                    or (trans.get(c["transcript_id"]) or {}).get("state") == "rejected"]
            if dead:
                out.append((q, "dismiss_link", "claim-rejected", "one of the two claims was rejected"))
            elif float(l["confidence"] or 0) < LOW_LINK_CONFIDENCE:
                out.append((q, "dismiss_link", "low-confidence",
                            f"confidence {float(l['confidence'] or 0):.2f} is below {LOW_LINK_CONFIDENCE}"))
    return out, (trans, claims, links)


def _apply_one(db, q, action, rule, why, ctx):
    trans, claims, links = ctx
    if action == "accept_transcript":
        t = trans.get(q["item_id"]) or {}
        _close(db, q["id"], "accepted", rule, why, {"transcript": {"state": t.get("state")}})
    elif action == "not_scored":
        c = claims[q["item_id"]]
        before = {k: c[k] for k in ("is_falsifiable", "review_state", "reviewed_by", "reviewed_at")}
        db.table("claims").update({"is_falsifiable": False, "review_state": "accepted",
                                   "reviewed_by": AUTO + rule, "reviewed_at": _now()}).eq("id", c["id"]).execute()
        _close(db, q["id"], "accepted", rule, why, {"claim": before})
    elif action == "accept_claim":
        c = claims[q["item_id"]]
        before = {k: c[k] for k in ("review_state", "reviewed_by", "reviewed_at")}
        db.table("claims").update({"review_state": "accepted", "reviewed_by": AUTO + rule,
                                   "reviewed_at": _now()}).eq("id", c["id"]).execute()
        _close(db, q["id"], "accepted", rule, why, {"claim": before})
    elif action == "dismiss_link":
        l = links[q["item_id"]]
        db.table("claim_links").update({"review_state": "rejected", "reviewed_by": AUTO + rule,
                                        "reviewed_at": _now()}).eq("id", l["id"]).execute()
        _close(db, q["id"], "rejected", rule, why, {"link": {"review_state": l["review_state"]}})
    else:
        raise ValueError(action)


def apply_rules(db, dry=False):
    items, ctx = plan(db)
    if not dry:
        for q, action, rule, why in items:
            _apply_one(db, q, action, rule, why, ctx)
    counts = {}
    for _, _, rule, _ in items:
        counts[rule] = counts.get(rule, 0) + 1
    return counts


def undo(db, qid, embed=None):
    """Put an automatically decided item back in the queue (see review_ops.undo)."""
    from review_ops import undo as undo_item
    q = db.table("review_queue").select("*").eq("id", qid).execute().data[0]
    if not is_auto(q):
        raise ValueError("Only automatic decisions can be undone here.")
    return undo_item(db, q["item_type"], q["item_id"], embed)


def auto_decided(db, limit=200):
    return db.table("review_queue").select("*").like("assigned_to", AUTO + "%") \
        .order("closed_at", desc=True).limit(limit).execute().data


# ---------------------------------------------------------------------------
# Forecast check (Haiku)
# ---------------------------------------------------------------------------

JUDGE_TOOL = {
    "name": "record_forecast_check",
    "description": "Record whether an extracted claim is a checkable forecast and whether its resolve-by date is right.",
    "input_schema": {
        "type": "object",
        "properties": {
            "verdict": {"type": "string", "enum": ["checkable", "not_checkable", "unsure"],
                        "description": "checkable: a forecast about a market, crop, price, trade flow, policy or industry "
                                       "outcome that someone outside could check from public data or news by the date. "
                                       "not_checkable: vague (no observable outcome), a conditional or speculative "
                                       "scenario the expert didn't commit to, about the speaker's own firm, client or "
                                       "plans, or not a forecast at all."},
            "problem": {"type": "string", "enum": ["none", "vague", "conditional_or_speculative", "own_firm_or_client",
                                                    "not_a_forecast", "claim_misstates_words"]},
            "date_matches_words": {"type": "string", "enum": ["yes", "implied", "no", "no_date_given"],
                                   "description": "yes: the expert named this date or period. implied: it follows "
                                                  "clearly from what they said (e.g. '2025/26 season' -> end of "
                                                  "September 2026). no: the date doesn't fit their words."},
            "suggested_resolve_by": {"type": "string", "description": "YYYY-MM-DD if date_matches_words is no or implied, else empty"},
            "confidence": {"type": "number", "description": "0 to 1"},
            "reason": {"type": "string", "description": "one short sentence for the reviewer"},
        },
        "required": ["verdict", "problem", "date_matches_words", "confidence", "reason"],
    },
}

JUDGE_SYSTEM = """You check claims extracted from expert interviews (agricultural commodities: palm oil, cocoa, \
coffee, oilseeds) before they go on a forecast ledger where they are later scored against what happened.

Judge only from what the expert said: the quote and the transcript passage around it. The extracted claim \
text may overstate them. The quote is often a short fragment; look for the commitment in the passage. \
If neither shows the expert making the claim, answer unsure.
A checkable forecast commits to an outcome that public data or news can confirm or refute: a price level, \
a production or export figure, a direction of change over a stated period, a policy or event happening by a date.
Not checkable: "could", "might", "would not surprise me" scenarios; trends with no measurable outcome \
("will stay under pressure", "will normalise"); anything about the speaker's own company, fund or client; \
background facts.
Be strict: when in doubt, answer unsure."""


CONTEXT_CHARS = 1500


def passage(text, c):
    """The part of the transcript around the claim: the stored quote is often only a fragment."""
    text = text or ""
    anchors = [c.get("verbatim_span") or ""]
    q = c.get("quantity_value")
    if q is not None:
        n = float(q)
        anchors += [f"{n:,.0f}", f"{n:.0f}", f"{n:g}"] if n == int(n) else [f"{n:g}"]
    for a in anchors:
        a = a.strip()[:80]
        i = text.find(a) if len(a) >= 2 else -1
        if i >= 0:
            s, e = max(0, i - CONTEXT_CHARS), min(len(text), i + len(a) + CONTEXT_CHARS // 2)
            return ("..." if s else "") + text[s:e] + ("..." if e < len(text) else "")
    return ""


def _judge_prompt(c):
    return "\n".join([
        f"Claim (extracted): {c['claim_text']}",
        f"Expert's words (quote stored with the claim, may be only a fragment): {c.get('verbatim_span') or '(not captured)'}",
        f"Transcript passage around it:\n<passage>\n{c.get('_passage') or '(not found)'}\n</passage>",
        f"Subject: {c.get('subject_entity') or '-'}",
        f"Quantity: {c.get('quantity_value') or '-'} {c.get('quantity_unit') or ''}",
        f"Said on: {c.get('observed_at') or 'unknown'}",
        f"Resolve-by date on the ledger: {c.get('horizon_end') or 'none'} "
        f"(source: {c.get('horizon_source') or 'none'}; 'inferred' means the extraction guessed it)",
    ])


def judge_claim(c):
    from llm import forced_tool_call
    return forced_tool_call(JUDGE_TOOL, _judge_prompt(c), system=JUDGE_SYSTEM, max_tokens=600, timeout=60)


def judge_action(c, v):
    """What an applied check would do; None leaves the item for a person."""
    conf = float(v.get("confidence") or 0)
    if conf < JUDGE_MIN_CONFIDENCE:
        return None
    if v["verdict"] == "checkable" and c.get("horizon_source") in ("stated", "confirmed") \
            and v.get("date_matches_words") == "yes":
        return "accept_claim"
    if v["verdict"] == "not_checkable":
        return "not_scored"
    return None


def suggestion(c, v):
    """One line for the reviewer: what the check recommends."""
    a = judge_action(c, v)
    if a == "accept_claim":
        return "accept as is"
    if a == "not_scored":
        return "keep as an ordinary claim, don't score"
    if v["verdict"] == "checkable" and v.get("date_matches_words") in ("implied", "yes"):
        d = v.get("suggested_resolve_by") or c.get("horizon_end")
        return f"accept and confirm the date {d}"
    if v["verdict"] == "checkable" and v.get("date_matches_words") == "no":
        return f"fix the date (suggested {v.get('suggested_resolve_by') or '?'}) then accept"
    return "needs a person"


def parse_check(reason):
    m = TAG.search(reason or "")
    return (m.group(1), float(m.group(2))) if m else (None, None)


def run_judge(db, runs=None, apply=False, max_items=60, recheck=False):
    """Check pending claims not yet checked; write the verdict onto the queue item."""
    from llm import MODEL, cost_usd
    if runs is None:
        from pipeline import Runs
        runs = Runs(db)
    queue, trans, claims, links = _load(db)
    todo = [q for q in queue if q["item_type"] == "claim" and q["item_id"] in claims
            and (recheck or "Auto-check:" not in (q.get("reason") or ""))][:max_items]
    texts = {}
    for tid in {claims[q["item_id"]]["transcript_id"] for q in todo}:
        texts[tid] = (db.table("transcripts").select("text").eq("id", tid).execute().data or [{}])[0].get("text")
    done, cost, decided = 0, 0.0, {}
    for q in todo:
        c = claims[q["item_id"]]
        c["_passage"] = passage(texts.get(c["transcript_id"]), c)
        run = runs.start("forecast_check", JUDGE_VERSION, c["id"], MODEL)
        try:
            v, usage = judge_claim(c)
        except Exception as e:
            runs.end(run, "failed", error=str(e)[:500])
            continue
        runs.end(run, "succeeded", usage)
        cost += cost_usd(usage)
        done += 1
        base = (q.get("reason") or "").split("\n\nAuto-check:")[0]
        line = (f"Auto-check: {v['verdict']} ({float(v.get('confidence') or 0):.2f}) · suggests: {suggestion(c, v)}"
                f" · {v.get('reason') or ''}"
                + (f" · problem: {v['problem']}" if v.get("problem") not in (None, "none") else "")
                + (f" · date {v['date_matches_words']}" if v.get("date_matches_words") else ""))
        db.table("review_queue").update({"reason": f"{base}\n\n{line}"[:1500]}).eq("id", q["id"]).execute()
        action = judge_action(c, v)
        if apply and action and UNDONE not in (q.get("reason") or ""):
            rule = "check-accept" if action == "accept_claim" else "check-not-checkable"
            _apply_one(db, q, action, rule, v.get("reason") or "", (trans, claims, links))
            decided[rule] = decided.get(rule, 0) + 1
    return {"checked": done, "cost_usd": round(cost, 4), "decided": decided, "left": len(todo) - done}


BULK_NOTE = "bulk: applied the auto-check suggestion"
SAFE_CONFIDENCE = 0.7


def suggested(item):
    """(action, date, confidence) parsed from the auto-check line on a claim queue item, or None.
    action: accept | confirm_date | not_scored."""
    reason = item.get("reason") or ""
    verdict, conf = parse_check(reason)
    if not verdict or "suggests: " not in reason:
        return None
    s = reason.split("suggests: ", 1)[1].split(" · ")[0]
    if s.startswith("accept as is"):
        return ("accept", None, conf)
    if s.startswith("accept and confirm the date"):
        m = re.search(r"(\d{4}-\d{2}-\d{2})", s)
        return ("confirm_date", m.group(1) if m else None, conf)
    if s.startswith("keep as an ordinary claim"):
        return ("not_scored", None, conf)
    return None


def apply_suggestion(db, item, reviewer, embed=None):
    """A person applying the check's suggestion (bulk action on the Review queue)."""
    from datetime import date
    from review_ops import decide_claim
    s = suggested(item)
    if not s:
        raise ValueError("No suggestion to apply.")
    action, d, _ = s
    c = item["claim"]
    if action == "accept":
        decide_claim(db, item, "accept", reviewer, BULK_NOTE, embed=embed)
    elif action == "confirm_date":
        edits = {}
        if d and d != c.get("horizon_end"):
            edits["horizon_end"] = date.fromisoformat(d)
        decide_claim(db, item, "accept", reviewer, BULK_NOTE, edits, horizon_confirmed=True, embed=embed)
    else:
        decide_claim(db, item, "accept", reviewer, BULK_NOTE, {"is_falsifiable": False}, embed=embed)


def judge_apply_enabled():
    return os.environ.get("AUTO_REVIEW_JUDGE", "suggest") == "apply"


def run(db, runs=None):
    """Called after every pipeline run. Never raises."""
    if os.environ.get("AUTO_REVIEW", "1") == "0":
        return None
    out = {"step": "auto_review"}
    try:
        out["rules"] = apply_rules(db)
        out["check"] = run_judge(db, runs, apply=judge_apply_enabled())
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {str(e)[:300]}"
    return out


# ---------------------------------------------------------------------------
# Agreement with people
# ---------------------------------------------------------------------------

def evaluate(db):
    """Compare the forecast check with decisions people made on claims that were checked."""
    from ops_data import _all
    qs = [q for q in _all(db.table("review_queue").select("*").eq("item_type", "claim")
                          .in_("state", ["accepted", "rejected"]))
          if not is_auto(q) and parse_check(q.get("reason"))[0] and (q.get("decision_note") or "") != BULK_NOTE]
    claims = {}
    ids = [q["item_id"] for q in qs]
    for i in range(0, len(ids), 100):
        for c in db.table("claims").select("id,is_falsifiable,review_state").in_("id", ids[i:i + 100]).execute().data:
            claims[c["id"]] = c
    rows = []
    for q in qs:
        verdict, conf = parse_check(q["reason"])
        c = claims.get(q["item_id"]) or {}
        human = "checkable" if (q["state"] == "accepted" and c.get("is_falsifiable")) else "not_checkable"
        rows.append((verdict, conf, human))
    sure = [r for r in rows if r[0] != "unsure" and r[1] >= JUDGE_MIN_CONFIDENCE]
    agree = sum(r[0] == r[2] for r in sure)
    wrong_accept = sum(r[0] == "checkable" and r[2] == "not_checkable" for r in sure)
    return {"people_decided": len(rows), "check_was_sure": len(sure), "agreed": agree,
            "agreement": round(agree / len(sure), 3) if sure else None,
            "check_said_checkable_people_didnt": wrong_accept,
            "left_for_people": len(rows) - len(sure)}


def main():
    from llm import load_env
    load_env()
    from db import admin
    db = admin()
    if "--eval" in sys.argv:
        print(json.dumps(evaluate(db), indent=2))
        return
    items, _ = plan(db)
    for q, action, rule, why in items:
        print(f"  {rule:16} {q['item_type']:11} {why}")
    print(f"{len(items)} item(s) decided by rules" + ("" if "--apply" in sys.argv else " (dry run, use --apply)"))
    if "--apply" in sys.argv:
        print(apply_rules(db))
    if "--judge" in sys.argv:
        print(json.dumps(run_judge(db, apply=judge_apply_enabled(), recheck="--recheck" in sys.argv)))


if __name__ == "__main__":
    main()
