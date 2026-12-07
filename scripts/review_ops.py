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

import json

OPEN = ("pending", "in_review")
BEFORE = "\n#before "          # decision_note = the reviewer's note, then what the decision changed (JSON), so it can be undone
UNDONE = "(decision undone: left for a person)"   # stops the automatic rules deciding the item again
KINDS = ["fact", "estimate", "forecast", "mechanism", "opinion"]


def now():
    return datetime.now(timezone.utc).isoformat()


def open_queue(db, item_type=None):
    q = db.table("review_queue").select("*").in_("state", list(OPEN))
    if item_type:
        q = q.eq("item_type", item_type)
    else:       # disagreements (claim_link) are reviewed on their own page
        q = q.neq("item_type", "claim_link")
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


def _close(db, item, state, reviewer, note, before=None):
    note = (note or "") + (BEFORE + json.dumps(before, default=str) if before else "")
    db.table("review_queue").update({
        "state": state, "assigned_to": reviewer or None, "decision_note": note or None,
        "closed_at": now()}).eq("id", item["id"]).execute()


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
    embed: function(list[str]) -> list[vector], used when the claim text changed.
    What the decision changed is stored on the queue item, so undo() can put it back."""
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
    before = {k: claim.get(k) for k in row if k != "embedding"}
    before.setdefault("review_state", claim.get("review_state"))
    before.setdefault("reviewed_by", claim.get("reviewed_by"))
    before.setdefault("reviewed_at", claim.get("reviewed_at"))
    db.table("claims").update(row).eq("id", claim["id"]).execute()
    _close(db, item, state, reviewer, note, {"claim": before})


def decide_transcript(db, item, decision, reviewer, note=""):
    t = item["transcript"]
    before = {"transcript": {"state": t["state"]}}
    if decision == "accept":
        if t["state"] not in ("quarantined",) and not t["is_synthetic"]:
            db.table("transcripts").update({"state": "live", "updated_at": now()}).eq("id", t["id"]).execute()
        state = "accepted"
    elif decision == "reject":
        was = db.table("claims").select("id,review_state,reviewed_by,reviewed_at").eq("transcript_id", t["id"]).execute().data
        before["claims"] = {c["id"]: [c["review_state"], c["reviewed_by"], c["reviewed_at"]] for c in was}
        db.table("transcripts").update({"state": "rejected", "updated_at": now()}).eq("id", t["id"]).execute()
        db.table("claims").update({"review_state": "rejected", "reviewed_by": reviewer or None,
                                   "reviewed_at": now()}).eq("transcript_id", t["id"]).execute()
        state = "rejected"
    elif decision == "escalate":
        state = "escalated"
    else:
        raise ValueError(f"unknown decision {decision}")
    _close(db, item, state, reviewer, note, before)


# ---------------------------------------------------------------------------------------
# Undo, and the list of recent decisions
# ---------------------------------------------------------------------------------------

def split_note(note):
    """(reviewer's note, what the decision changed)"""
    note = note or ""
    if BEFORE in note:
        text, raw = note.split(BEFORE, 1)
        try:
            return text, json.loads(raw)
        except ValueError:
            return text, {}
    return note, {}


def undo(db, item_type, item_id, embed=None):
    """Put a decided item back in the queue as it was before the decision (by a person or an automatic
    rule). Decisions made before snapshots were kept are reset to pending without reverting any edits.
    Returns False when there was nothing to undo."""
    rows = db.table("review_queue").select("*").eq("item_type", item_type).eq("item_id", item_id).execute().data
    q = rows[0] if rows else None
    before = split_note(q.get("decision_note"))[1] if q else {}

    if item_type == "claim_link":
        fields = dict(before.get("link") or {})
        fields.setdefault("review_state", "pending")
        fields.setdefault("reviewed_by", None)
        fields.setdefault("reviewed_at", None)
        db.table("claim_links").update(fields).eq("id", item_id).execute()
    elif item_type == "claim":
        fields = dict(before.get("claim") or {})
        fields.setdefault("review_state", "pending")
        fields.setdefault("reviewed_by", None)
        fields.setdefault("reviewed_at", None)
        if "claim_text" in fields and embed:
            fields["embedding"] = embed([fields["claim_text"]])[0]
        db.table("claims").update(fields).eq("id", item_id).execute()
    elif item_type in ("transcript", "extraction"):
        t = before.get("transcript")
        if t:
            db.table("transcripts").update({"state": t["state"], "updated_at": now()}).eq("id", item_id).execute()
        else:
            cur = db.table("transcripts").select("state").eq("id", item_id).execute().data
            if cur and cur[0]["state"] == "rejected":
                db.table("transcripts").update({"state": "review", "updated_at": now()}).eq("id", item_id).execute()
                before["claims"] = {c["id"]: ["pending", None, None] for c in db.table("claims").select("id")
                                    .eq("transcript_id", item_id).eq("review_state", "rejected").execute().data}
        groups = {}
        for cid, st_ in (before.get("claims") or {}).items():
            groups.setdefault(tuple(st_), []).append(cid)
        for (rs, by, at), ids in groups.items():
            for i in range(0, len(ids), 100):
                db.table("claims").update({"review_state": rs, "reviewed_by": by, "reviewed_at": at}) \
                    .in_("id", ids[i:i + 100]).execute()
    else:
        return False

    if q:
        reason = q.get("reason") or ""
        db.table("review_queue").update({
            "state": "pending", "assigned_to": None, "closed_at": None, "decision_note": None,
            "reason": reason if UNDONE in reason else f"{reason} {UNDONE}"}).eq("id", q["id"]).execute()
    return True


def recent_decisions(db, limit=40, who=None):
    """Latest decided queue items, newest first. who: 'auto', 'people', or None for everything."""
    q = db.table("review_queue").select("*").in_("state", ["accepted", "rejected", "escalated"]) \
        .not_.is_("closed_at", "null").order("closed_at", desc=True).limit(limit * 3 if who else limit)
    rows = q.execute().data
    if who == "auto":
        rows = [r for r in rows if (r.get("assigned_to") or "").startswith("auto:")]
    elif who == "people":
        rows = [r for r in rows if not (r.get("assigned_to") or "").startswith("auto:")]
    rows = rows[:limit]
    ids = {t: [r["item_id"] for r in rows if r["item_type"] == t] for t in ("claim", "transcript", "claim_link")}
    text = {}
    if ids["claim"]:
        for c in db.table("claims").select("id,claim_text").in_("id", ids["claim"]).execute().data:
            text[c["id"]] = c["claim_text"]
    if ids["transcript"]:
        for t in db.table("transcripts").select("id,legacy_interview_id").in_("id", ids["transcript"]).execute().data:
            text[t["id"]] = f"Call {t['legacy_interview_id']}"
    for r in rows:
        r["label"] = text.get(r["item_id"]) or (r.get("reason") or "")[:200]
        r["note_text"] = split_note(r.get("decision_note"))[0]
    return rows
