"""
Disagreements (claim_links) for the review UI. A reviewer marks each contradiction as real
(accepted: a lead for an Opinion Note or a follow-up call) or a false alarm (rejected: search
stops mentioning it). Other link kinds can be reviewed the same way but don't queue.
"""

from datetime import datetime, timezone

_NONE = ["00000000-0000-0000-0000-000000000000"]


def _now():
    return datetime.now(timezone.utc).isoformat()


def list_links(db, kinds=("contradicts",), states=("pending",), include_synthetic=False, synthetic_only=False):
    from ops_data import _all
    q = db.table("claim_links").select("*").in_("kind", list(kinds)).in_("review_state", list(states))
    links = _all(q.order("confidence", desc=True))
    cids = list({x for l in links for x in (l["from_claim_id"], l["to_claim_id"])})
    claims = {}
    for i in range(0, len(cids), 100):
        for c in db.table("claims").select("id,claim_text,verbatim_span,kind,polarity,horizon_end,observed_at,"
                                           "expert_id,transcript_id,engagement_id").in_("id", cids[i:i + 100]).execute().data:
            claims[c["id"]] = c
    tids = list({c["transcript_id"] for c in claims.values()}) or _NONE
    trans = {t["id"]: t for t in db.table("transcripts").select("id,legacy_interview_id,is_synthetic,engagement_id")
             .in_("id", tids).execute().data}
    eids = list({c["expert_id"] for c in claims.values() if c["expert_id"]}) or _NONE
    experts = {e["id"]: e for e in db.table("experts").select("id,full_name,current_title").in_("id", eids).execute().data}
    gids = list({t["engagement_id"] for t in trans.values() if t["engagement_id"]}) or _NONE
    dates = {g["id"]: g["call_date"] for g in db.table("engagements").select("id,call_date").in_("id", gids).execute().data}

    out = []
    for l in links:
        a, b = claims.get(l["from_claim_id"]), claims.get(l["to_claim_id"])
        if not a or not b:
            continue
        ta, tb = trans[a["transcript_id"]], trans[b["transcript_id"]]
        synth = ta["is_synthetic"] or tb["is_synthetic"]
        if (synthetic_only and not synth) or (not synthetic_only and not include_synthetic and synth):
            continue
        for c, t in ((a, ta), (b, tb)):
            c["expert"] = experts.get(c["expert_id"]) or {}
            c["call"] = t["legacy_interview_id"]
            c["said_on"] = c.get("observed_at") or dates.get(t["engagement_id"])
        out.append({**l, "a": a, "b": b, "is_synthetic": synth})
    return out


def decide_link(db, link, decision, reviewer, note=None):
    if decision not in ("accept", "reject"):
        raise ValueError("decision must be accept or reject")
    if not reviewer:
        raise ValueError("Sign in or enter your name so the decision records who made it.")
    from review_ops import BEFORE
    import json
    state = "accepted" if decision == "accept" else "rejected"
    before = {"link": {"review_state": link.get("review_state"), "reviewed_by": link.get("reviewed_by"),
                       "reviewed_at": link.get("reviewed_at")}}
    db.table("claim_links").update({"review_state": state, "reviewed_by": reviewer, "reviewed_at": _now()}) \
        .eq("id", link["id"]).execute()
    db.table("review_queue").update({"state": state, "assigned_to": reviewer,
                                     "decision_note": (note or "") + BEFORE + json.dumps(before, default=str),
                                     "closed_at": _now()}).eq("item_type", "claim_link").eq("item_id", link["id"]).execute()
