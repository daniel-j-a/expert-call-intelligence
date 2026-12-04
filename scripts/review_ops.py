"""
Review queue actions (Tier 1 step 6), kept outside Streamlit so they can be tested directly.

Queue items:
  claim       a falsifiable claim: confirm it's a real forecast and check its horizon
  extraction  claim extraction failed validation, so no claims were written
  transcript  flagged at profile extraction, or quarantined by the pipeline

Decisions: accept / reject / escalate. Every decision records who, when and an optional note
on the queue item, and the matching state on the claim or transcript:
  claim accepted   review_state 'accepted'; edits saved (claim text re-embedded); a horizon the
                   reviewer confirmed becomes horizon_source 'confirmed'
  claim rejected   review_state 'rejected': search_claims_hybrid stops returning it
  transcript       accepted -> 'live' (synthetic stays 'review', quarantined stays quarantined);
                   rejected -> 'rejected' and its claims are rejected too
"""

from datetime import date, datetime, timezone

OPEN = ("pending", "in_review")
KINDS = ["fact", "estimate", "forecast", "mechanism", "opinion"]


def now():
    return datetime.now(timezone.utc).isoformat()


def open_queue(db, item_type=None):
    q = db.table("review_queue").select("*").in_("state", list(OPEN))
    if item_type:
        q = q.eq("item_type", item_type)
    items = q.order("priority").order("opened_at").execute().data

    claim_ids = [i["item_id"] for i in items if i["item_type"] == "claim"]
    claims = {}
    for i in range(0, len(claim_ids), 100):
        for c in db.table("claims").select(
                "id,claim_text,verbatim_span,kind,is_falsifiable,polarity,stated_confidence,subject_entity,"
                "quantity_value,quantity_unit,horizon_start,horizon_end,horizon_source,observed_at,"
                "review_state,transcript_id,expert_id").in_("id", claim_ids[i:i + 100]).execute().data:
            claims[c["id"]] = c
    trans_ids = {c["transcript_id"] for c in claims.values()} | \
                {i["item_id"] for i in items if i["item_type"] != "claim"}
    trans = {t["id"]: t for t in db.table("transcripts").select(
        "id,legacy_interview_id,source_filename,state,quarantine_reason,is_synthetic,engagement_id")
        .in_("id", list(trans_ids) or ["00000000-0000-0000-0000-000000000000"]).execute().data}
    expert_ids = {c["expert_id"] for c in claims.values() if c.get("expert_id")}
    experts = {e["id"]: e for e in db.table("experts").select("id,full_name,current_title")
               .in_("id", list(expert_ids) or ["00000000-0000-0000-0000-000000000000"]).execute().data}

    for it in items:
        if it["item_type"] == "claim":
            c = claims.get(it["item_id"])
            it["claim"] = c
            it["transcript"] = trans.get(c["transcript_id"]) if c else None
            it["expert"] = experts.get(c["expert_id"]) if c else None
        else:
            it["transcript"] = trans.get(it["item_id"])
    return items


def _close(db, item, state, reviewer, note):
    db.table("review_queue").update({
        "state": state, "assigned_to": reviewer or None, "decision_note": note or None,
        "closed_at": None if state == "escalated" else now()}).eq("id", item["id"]).execute()


def check_claim_edits(edits):
    """Same rules as extraction validation: a falsifiable claim is a forecast with a horizon."""
    problems = []
    if edits.get("is_falsifiable"):
        if edits.get("kind") != "forecast":
            problems.append("A falsifiable claim must be a forecast.")
        if not edits.get("horizon_end"):
            problems.append("A falsifiable claim needs a horizon end date.")
    if not (edits.get("claim_text") or "").strip():
        problems.append("Claim text can't be empty.")
    return problems


def decide_claim(db, item, decision, reviewer, note="", edits=None, horizon_confirmed=False, embed=None):
    """decision: accept | reject | escalate. edits: dict of changed claim fields (accept only).
    embed: function(list[str]) -> list[vector], used when the claim text changed."""
    claim = item["claim"]
    row = {"reviewed_by": reviewer or None, "reviewed_at": now()}
    if decision == "accept":
        edits = dict(edits or {})
        merged = {**claim, **edits}
        problems = check_claim_edits(merged)
        if problems:
            raise ValueError(" ".join(problems))
        if not merged["is_falsifiable"]:
            edits.update(horizon_start=None, horizon_end=None, horizon_source=None)
        elif horizon_confirmed:
            edits["horizon_source"] = "confirmed"
        for k in ("horizon_start", "horizon_end"):
            if isinstance(edits.get(k), date):
                edits[k] = edits[k].isoformat()
        if "claim_text" in edits and edits["claim_text"] != claim["claim_text"] and embed:
            edits["embedding"] = embed([edits["claim_text"]])[0]
        row.update(edits, review_state="accepted")
        state = "accepted"
    elif decision == "reject":
        row["review_state"] = "rejected"
        state = "rejected"
    elif decision == "escalate":
        row["review_state"] = "escalated"
        state = "escalated"
    else:
        raise ValueError(f"unknown decision {decision}")
    db.table("claims").update(row).eq("id", claim["id"]).execute()
    _close(db, item, state, reviewer, note)


def decide_transcript(db, item, decision, reviewer, note=""):
    t = item["transcript"]
    if decision == "accept":
        if t["state"] not in ("quarantined",) and not t["is_synthetic"]:
            db.table("transcripts").update({"state": "live", "updated_at": now()}).eq("id", t["id"]).execute()
        state = "accepted"
    elif decision == "reject":
        db.table("transcripts").update({"state": "rejected", "updated_at": now()}).eq("id", t["id"]).execute()
        db.table("claims").update({"review_state": "rejected", "reviewed_by": reviewer or None,
                                   "reviewed_at": now()}).eq("transcript_id", t["id"]).execute()
        state = "rejected"
    elif decision == "escalate":
        state = "escalated"
    else:
        raise ValueError(f"unknown decision {decision}")
    _close(db, item, state, reviewer, note)
