"""
Forecast outcomes (spec v0.2 §3.13 / §4.5, Tier 1 manual resolution). No LLM calls.

A forecast can be resolved when:
  - it is falsifiable and a reviewer accepted it in the review queue (so it's a real forecast)
  - its horizon is stated by the expert or confirmed by the reviewer (inferred horizons are
    never scored, spec C4)
  - the horizon end date has passed
Forecasts past their horizon that miss one of the first two conditions are listed separately,
so they can be sent back through the review queue.

A person enters the outcome, evidence and (optionally) the consensus baseline at the time of
the call; scores follow the spec. One resolution per claim; saving again replaces it.
"""

from datetime import date, datetime, timedelta, timezone

OUTCOMES = ["held", "partially_held", "failed", "unresolvable", "expired_no_data"]
OUTCOME_LABEL = {"held": "Held", "partially_held": "Partially held", "failed": "Failed",
                 "unresolvable": "Can't be checked (data doesn't measure it)",
                 "expired_no_data": "No data yet / incomplete"}
SCORE = {"held": 1.0, "partially_held": 0.5, "failed": 0.0}
BASELINE_KINDS = ["none", "official_forecast", "futures_curve", "no_change", "expert_consensus"]
BASELINE_LABEL = {"none": "No baseline available", "official_forecast": "Official forecast (e.g. USDA, FranceAgriMer)",
                  "futures_curve": "Futures curve", "no_change": "No change from the level at the call",
                  "expert_consensus": "Consensus of other experts"}

# Spec §4.5, fixed before any scoring. Changing these later invalidates earlier scores.
TOLERANCE_RULES = [
    ("Point estimate with unit", "within ±10%", "within ±25%", "outside ±25%"),
    ("Direction (\"will rise\")", "right direction, moved > 2%", "right direction, moved < 2%", "wrong direction"),
    ("Threshold (\"above 8 MMT\")", "threshold crossed", "within 5% of threshold", "clearly not crossed"),
    ("Range", "inside the range", "within 10% of a bound", "outside"),
    ("Event (\"X by Q3\")", "happened in the window", "happened within one quarter after", "didn't happen"),
]
TOLERANCE_VERSION = "tolerance@v1 (spec v0.2 §4.5)"

_NONE = ["00000000-0000-0000-0000-000000000000"]


def _now():
    return datetime.now(timezone.utc).isoformat()


def forecasts(db, include_synthetic=False, today=None, upcoming_days=90, synthetic_only=False):
    """Falsifiable, non-rejected claims sorted into: due, blocked, upcoming, resolved."""
    today = today or date.today()
    claims = db.table("claims").select(
        "id,claim_text,verbatim_span,polarity,stated_confidence,subject_entity,quantity_value,quantity_unit,"
        "quantity_basis,horizon_start,horizon_end,horizon_source,observed_at,review_state,transcript_id,expert_id") \
        .eq("is_falsifiable", True).neq("review_state", "rejected").execute().data
    tids = list({c["transcript_id"] for c in claims}) or _NONE
    trans = {t["id"]: t for t in db.table("transcripts").select("id,legacy_interview_id,is_synthetic,state")
             .in_("id", tids).execute().data}
    claims = [c for c in claims if (t := trans.get(c["transcript_id"])) and t["state"] != "rejected"
              and (t["is_synthetic"] if synthetic_only else (include_synthetic or not t["is_synthetic"]))]
    eids = list({c["expert_id"] for c in claims if c["expert_id"]}) or _NONE
    experts = {e["id"]: e for e in db.table("experts").select("id,full_name,current_title").in_("id", eids).execute().data}
    cids = [c["id"] for c in claims]
    res = {}
    for i in range(0, len(cids), 100):
        for r in db.table("claim_resolutions").select("*").in_("claim_id", cids[i:i + 100]).execute().data:
            res[r["claim_id"]] = r

    out = {"due": [], "blocked": [], "upcoming": [], "resolved": []}
    for c in claims:
        c["expert"] = experts.get(c["expert_id"]) or {}
        c["call"] = trans[c["transcript_id"]]["legacy_interview_id"]
        c["is_synthetic"] = trans[c["transcript_id"]]["is_synthetic"]
        c["resolution"] = res.get(c["id"])
        end = date.fromisoformat(c["horizon_end"]) if c["horizon_end"] else None
        if c["resolution"]:
            out["resolved"].append(c)
        elif end and end <= today:
            c["blockers"] = blockers(c)
            out["blocked" if c["blockers"] else "due"].append(c)
        elif end and end <= today + timedelta(days=upcoming_days):
            out["upcoming"].append(c)
    for k in out:
        out[k].sort(key=lambda c: c["horizon_end"] or "9999")
    return out


def blockers(claim):
    b = []
    if claim["review_state"] != "accepted":
        b.append("not yet confirmed as a forecast in the review queue")
    if claim["horizon_source"] not in ("stated", "confirmed"):
        b.append("horizon was inferred by the model; confirm it in the review queue")
    return b


def check_resolution(form):
    """Problems that stop a resolution being saved (empty list = fine)."""
    p = []
    outcome = form.get("outcome")
    if outcome not in OUTCOMES:
        p.append("Pick an outcome.")
    ev = form.get("evidence") or {}
    if outcome in SCORE and not ((ev.get("source_url") or "").strip() or (ev.get("note") or "").strip()):
        p.append("Add a source link or a note saying what was observed, so someone else can check the outcome.")
    if outcome in SCORE and not (form.get("tolerance_note") or "").strip():
        p.append("Say which tolerance rule you applied (e.g. 'direction: prices fell 6%').")
    bk = form.get("baseline_kind") or "none"
    if bk not in BASELINE_KINDS:
        p.append("Unknown baseline type.")
    if bk != "none" and outcome in SCORE and form.get("baseline_outcome") not in SCORE:
        p.append("Score the baseline with the same rule (held / partially held / failed), or choose 'No baseline'.")
    return p


def scores(form):
    s = SCORE.get(form["outcome"])
    bk = form.get("baseline_kind") or "none"
    bs = SCORE.get(form.get("baseline_outcome")) if bk != "none" and s is not None else None
    beat = None if s is None or bs is None else max(0.0, min(1.0, s - bs))
    return s, bs, beat


def resolve(db, claim, form, resolver):
    """Save (or replace) the resolution for a due claim. Returns the row; raises ValueError on bad input."""
    problems = check_resolution(form)
    if blockers(claim):
        problems.append("This forecast can't be resolved yet: " + "; ".join(blockers(claim)) + ".")
    if claim.get("horizon_end") and date.fromisoformat(claim["horizon_end"]) > date.today():
        problems.append("The forecast's horizon hasn't passed yet.")
    if not resolver:
        problems.append("Sign in or enter your name so the resolution records who made it.")
    if problems:
        raise ValueError(" ".join(problems))
    s, bs, beat = scores(form)
    bk = form.get("baseline_kind") or "none"
    ev = {k: v for k, v in (form.get("evidence") or {}).items() if v not in (None, "")}
    ev["tolerance_rules"] = TOLERANCE_VERSION
    row = {
        "claim_id": claim["id"], "outcome": form["outcome"], "score": s,
        "baseline_kind": None if bk == "none" else bk,
        "baseline_value": form.get("baseline_value") if bk != "none" else None,
        "baseline_score": bs, "beat_baseline": beat,
        "method": form.get("method") or "analyst_manual", "evidence": ev,
        "tolerance_note": (form.get("tolerance_note") or "").strip() or None,
        "resolved_on": date.today().isoformat(),
        "review_state": "accepted", "reviewed_by": resolver, "updated_at": _now(),
    }
    return db.table("claim_resolutions").upsert(row, on_conflict="claim_id").execute().data[0]


def undo(db, claim_id):
    db.table("claim_resolutions").delete().eq("claim_id", claim_id).execute()


def summary(resolved):
    """Internal ledger numbers. Never shown to clients or experts as numbers (spec §7.3)."""
    scored = [c["resolution"] for c in resolved if c["resolution"]["score"] is not None
              and c["resolution"]["review_state"] == "accepted"]
    with_base = [r for r in scored if r["beat_baseline"] is not None]
    return {
        "resolved": len(resolved),
        "scored": len(scored),
        "hit_rate": (sum(float(r["score"]) for r in scored) / len(scored)) if scored else None,
        "with_baseline": len(with_base),
        "beat_baseline_rate": (sum(float(r["beat_baseline"]) for r in with_base) / len(with_base)) if with_base else None,
        "unscored": len(resolved) - len(scored),
    }
