"""
Numbers for the ops dashboard (Tier 1 step 6). Plain queries over the Tier 1 tables, no LLM.
Synthetic test calls are left out unless include_synthetic=True.
"""

from collections import Counter
import re
from datetime import date, datetime, timedelta, timezone


def _all(q, page=1000):
    rows, start = [], 0
    while True:
        chunk = q.range(start, start + page - 1).execute().data
        rows += chunk
        if len(chunk) < page:
            return rows
        start += page


def _ts(s):
    """Postgres timestamps; pads fractional seconds to 6 digits for Python 3.9's fromisoformat."""
    if not s:
        return None
    s = re.sub(r"\.(\d{1,6})(?=[+-]|$)", lambda m: "." + m.group(1).ljust(6, "0"), s.replace("Z", "+00:00"))
    return datetime.fromisoformat(s)


def collect(db, include_synthetic=False, today=None, synthetic_only=False):
    today = today or date.today()
    now = datetime.now(timezone.utc)
    d7, d30 = now - timedelta(days=7), now - timedelta(days=30)

    trans = _all(db.table("transcripts").select(
        "id,legacy_interview_id,source,source_filename,state,quarantine_reason,is_synthetic,engagement_id,created_at,updated_at"))
    if synthetic_only:          # demo mode
        trans = [t for t in trans if t["is_synthetic"]]
    elif not include_synthetic:
        trans = [t for t in trans if not t["is_synthetic"]]
    tids = {t["id"] for t in trans}
    engs = {e["id"]: e for e in _all(db.table("engagements").select("id,kind,call_date"))}
    ee = _all(db.table("engagement_experts").select("engagement_id,expert_id"))
    experts = {e["id"]: e for e in _all(db.table("experts").select("id,full_name,is_synthetic"))}
    if synthetic_only:
        experts = {k: v for k, v in experts.items() if v["is_synthetic"]}
    elif not include_synthetic:
        experts = {k: v for k, v in experts.items() if not v["is_synthetic"]}
    direct_experts = {x["expert_id"] for x in ee
                      if engs.get(x["engagement_id"], {}).get("kind") != "discovery" and x["expert_id"] in experts}

    claims = [c for c in _all(db.table("claims").select(
        "id,transcript_id,expert_id,kind,is_falsifiable,horizon_end,horizon_source,review_state,claim_text"))
        if c["transcript_id"] in tids]
    queue = _all(db.table("review_queue").select("id,item_type,item_id,priority,state,opened_at,reason"))
    claim_tid = {c["id"]: c["transcript_id"] for c in claims}
    try:
        links = [l for l in _all(db.table("claim_links").select("id,from_claim_id,to_claim_id,kind,confidence,review_state"))
                 if l["from_claim_id"] in claim_tid and l["to_claim_id"] in claim_tid]
    except Exception:          # claim_links not created yet
        links = []
    link_tid = {l["id"]: claim_tid[l["from_claim_id"]] for l in links}

    def _q_tid(q):
        return (claim_tid.get(q["item_id"]) if q["item_type"] == "claim"
                else link_tid.get(q["item_id"]) if q["item_type"] == "claim_link" else q["item_id"])
    queue = [q for q in queue if _q_tid(q) in tids]
    open_q = [q for q in queue if q["state"] in ("pending", "in_review")]

    runs = _all(db.table("agent_runs").select("agent,state,cost_usd,error,trigger_ref,started_at,latency_ms")
                .gte("started_at", d30.isoformat()))
    searches = _all(db.table("search_log").select("query,search_path,result_ids,latency_ms,answer_cost_usd,rating,created_at,options,user_email")
                    .gte("created_at", d30.isoformat()))
    searches = [s for s in searches if (s.get("options") or {}).get("answered", True)]

    # Coverage: experts per commodity (L2) and per regulation, from expert calls only
    cov = _all(db.table("expert_coverage").select("expert_id,node_id"))
    nodes = {n["id"]: n for n in _all(db.table("taxonomy_nodes").select("id,kind,path,label"))}
    per_commodity, per_reg = Counter(), Counter()
    cov_who = {}     # label -> {"node_id", "experts": {id: name}} for click-through
    for r in cov:
        if r["expert_id"] not in experts:
            continue
        n = nodes.get(r["node_id"])
        if n and n["kind"] == "commodity" and n["path"].count("/") == 1:
            per_commodity[n["label"]] += 1
            cov_who.setdefault(n["label"], {"node_id": n["id"], "experts": {}})["experts"][r["expert_id"]] = experts[r["expert_id"]]["full_name"]
        elif n and n["kind"] == "regulation_certification":
            per_reg[n["label"]] += 1
            cov_who.setdefault(n["label"], {"node_id": n["id"], "experts": {}})["experts"][r["expert_id"]] = experts[r["expert_id"]]["full_name"]
    l2_total = sum(1 for n in nodes.values() if n["kind"] == "commodity" and n["path"].count("/") == 1)

    # Claim ledger
    live_claims = [c for c in claims if c["review_state"] != "rejected"]
    fals = [c for c in live_claims if c["is_falsifiable"]]
    due = sorted([c for c in fals if c["horizon_end"] and date.fromisoformat(c["horizon_end"]) <= today + timedelta(days=90)],
                 key=lambda c: c["horizon_end"])
    names = {k: v["full_name"] for k, v in experts.items()}
    legacy = {t["id"]: t["legacy_interview_id"] for t in trans}

    # Search health
    s7 = [s for s in searches if _ts(s["created_at"]) >= d7]
    rated = [s for s in searches if s["rating"] is not None]
    lat = sorted(s["latency_ms"] for s in searches if s["latency_ms"] is not None)

    # Pipeline
    pipe = [r for r in runs if r["agent"] == "pipeline"]
    # Only each file's latest attempt counts: a file that failed and then went through is fine
    latest = {}
    for r in sorted(pipe, key=lambda r: r["started_at"]):
        latest[r["trigger_ref"]] = r
    pipe_fail_7 = [r for r in latest.values() if r["state"] == "failed" and _ts(r["started_at"]) >= d7]
    drive_trans = [t for t in trans if t["source"] == "drive"]
    last_drive = max((t["created_at"] for t in drive_trans), default=None)

    cost_runs = sum(float(r["cost_usd"] or 0) for r in runs)
    cost_search = sum(float(s["answer_cost_usd"] or 0) for s in searches)
    per_transcript = [float(r["cost_usd"] or 0) for r in runs if r["agent"] in ("profile", "claims")]

    # each item: (level, title, detail, links); a link is ("page", path, label), ("anchor", id, label) or ("url", url, label)
    PIPE = ("anchor", "pipeline", "Pipeline")
    attention = []
    stuck = [t for t in trans if t["state"] in ("received", "converting", "extracting")
             and _ts(t["updated_at"]) < now - timedelta(hours=1)]
    if stuck:
        attention.append(("warning", f"{len(stuck)} transcript(s) stuck mid-pipeline for over an hour",
                          ", ".join(t["legacy_interview_id"] or t["source_filename"] for t in stuck)
                          + ". Check Recent failed steps below; if nothing moves, drop the file into the Drive Inbox again.",
                          [PIPE]))
    # Quarantine covers files rejected before a transcript row exists (e.g. unreadable), so it
    # comes from the pipeline runs (30 days), not from transcripts.state
    q_files = [r for r in latest.values() if r["state"] == "failed"
               and (r["error"] or "").startswith("quarantined")]
    retrying = [r for r in pipe_fail_7 if not (r["error"] or "").startswith("quarantined")]
    if q_files:
        attention.append(("warning", f"{len(q_files)} file(s) sent to Quarantine in the last 30 days",
                          "; ".join((r["error"] or "")[13:110] for r in q_files[:3])
                          + ". In Google Drive: open the Quarantine folder, fix the file, and move it back to the Inbox (or delete it).",
                          [PIPE]))
    if retrying:
        attention.append(("warning", f"{len(retrying)} file(s) failing and waiting to retry",
                          (retrying[-1]["error"] or "")[:160]
                          + ". Retries automatically every 15 min; if it keeps failing, see Recent failed steps below.",
                          [PIPE]))
    fallback = [s for s in searches if "failed" in (s["search_path"] or "")]
    if fallback:
        attention.append(("warning", f"{len(fallback)} search(es) ran keyword-only because vector search failed",
                          "Usually the Voyage rate limit. In the Voyage dashboard, add a payment method under Billing to lift it.",
                          [("url", "https://dashboard.voyageai.com/", "Voyage dashboard"), ("anchor", "search-health-30-days", "Search health")]))
    old_q = [q for q in open_q if _ts(q["opened_at"]) < now - timedelta(days=7)]
    if old_q:
        attention.append(("info", f"{len(old_q)} review item(s) open for more than 7 days",
                          "Oldest opened " + min(q["opened_at"] for q in old_q)[:10],
                          [("page", "pages/1_Review_queue.py", "Review queue")]))
    try:
        resolutions = {r["claim_id"]: r for r in _all(db.table("claim_resolutions").select(
            "claim_id,outcome,score,beat_baseline,review_state"))}
    except Exception:          # table not created yet
        resolutions = {}
    overdue = [c for c in fals if c["horizon_end"] and date.fromisoformat(c["horizon_end"]) <= today
               and c["id"] not in resolutions]
    ready = [c for c in overdue if c["review_state"] == "accepted" and c["horizon_source"] in ("stated", "confirmed")]
    if ready:
        attention.append(("warning", f"{len(ready)} confirmed forecast(s) past their horizon, waiting for an outcome",
                          "Record them on the Forecasts page: check against public data where available, or record the outcome by hand.",
                          [("page", "pages/3_Forecast_outcomes.py", "Forecasts")]))
    if len(overdue) > len(ready):
        attention.append(("info", f"{len(overdue) - len(ready)} forecast(s) past their horizon but not confirmed",
                          "Accept them and confirm the horizon in the review queue before they can be scored.",
                          [("page", "pages/1_Review_queue.py", "Review queue")]))
    try:
        evals = db.table("eval_runs").select("suite,passed,total,ok,metrics,run_at") \
            .order("run_at", desc=True).limit(10).execute().data
    except Exception:          # table not created yet
        evals = []
    last_eval = evals[0] if evals else None
    if last_eval and not last_eval["ok"]:
        attention.append(("warning", f"Retrieval eval below the bar: {last_eval['passed']}/{last_eval['total']} questions pass",
                          f"Run {last_eval['run_at'][:10]}. See the per-question results under Weekly retrieval eval.",
                          [("anchor", "weekly-retrieval-eval", "Weekly eval")]))
    elif not last_eval or _ts(last_eval["run_at"]) < now - timedelta(days=8):
        attention.append(("info", "No retrieval eval in the last 8 days",
                          "The weekly eval runs on Modal on Mondays. In Modal (Apps → expert-intel-app), open the logs for the weekly_eval run, "
                          "or run a custom question here to test search now.",
                          [("url", "https://modal.com/apps", "Modal logs"),
                           ("anchor", "weekly-retrieval-eval", "Weekly eval")]))
    open_contra = [l for l in links if l["kind"] == "contradicts" and l["review_state"] == "pending"]
    if open_contra:
        attention.append(("info", f"{len(open_contra)} disagreement(s) between experts waiting for review",
                          "Real ones are leads for an Opinion Note or a follow-up call. Open them on the Disagreements page.",
                          [("page", "pages/4_Disagreements.py", "Disagreements")]))
    try:                                  # scheduled calls whose date passed with no transcript (tier1_experts.sql)
        sched = _all(db.table("engagements").select("id,kind,status,call_date,scheduled_at").eq("status", "scheduled"))
        who = {}
        for x in _all(db.table("engagement_experts").select("engagement_id,expert_id")):
            who.setdefault(x["engagement_id"], set()).add(x["expert_id"])
        synth = {x["id"] for x in _all(db.table("experts").select("id").eq("is_synthetic", True))}

        def _syn(g):
            ids = who.get(g["id"]) or set()
            return bool(ids) and ids <= synth
        cutoff = (today - timedelta(days=3)).isoformat()
        late = [g for g in sched if g["kind"] != "counsel" and ((g.get("scheduled_at") or "")[:10] or g.get("call_date") or "9999") < cutoff
                and (_syn(g) if synthetic_only else (include_synthetic or not _syn(g)))]
    except Exception:
        late = []
    if late:
        attention.append(("warning", f"{len(late)} past call(s) still marked scheduled, with no transcript",
                          "Upload the transcript to the Drive Inbox, or mark the call completed, cancelled or no-show "
                          "on the expert's profile (Experts page).",
                          [("page", "pages/5_Experts.py", "Experts")]))
    try:
        from triangulate import unchecked
        n_unchecked = len(unchecked(db))
    except Exception:                    # claim_links / function not created yet
        n_unchecked = None
    if n_unchecked:
        attention.append(("warning" if n_unchecked > 80 else "info",
                          f"{n_unchecked} claim(s) not yet checked for disagreements",
                          "Checked automatically after each Drive run (every 15 min, up to 80 claims a run). "
                          "If this number doesn't fall, look at Recent failed steps (step: triangulation).",
                          [PIPE]))
    attention.append(("info", "No redaction step (internal prototype)",
                      "Client names stay in transcripts. Required before anything is client-facing (spec §14). "
                      "Outside the app: see docs/client_name_clearing_plan.md.", []))

    return {
        "overview": {
            "experts_searchable": len(direct_experts),
            "interviewees": len({x["expert_id"] for x in ee if x["expert_id"] in experts}),
            "transcripts": len(trans),
            "open_review": len(open_q),
            "open_review_claims": sum(1 for q in open_q if q["item_type"] == "claim"),
            "falsifiable": len(fals),
            "falsifiable_accepted": sum(1 for c in fals if c["review_state"] == "accepted"),
            "questions_7d": len(s7),
            "helpful_rate": (sum(1 for s in rated if s["rating"] == 1) / len(rated)) if rated else None,
            "rated": len(rated),
            "cost_30d": cost_runs + cost_search,
            "cost_per_question": (cost_search / len(searches)) if searches else None,
            "cost_per_transcript": (sum(per_transcript) / max(1, len([r for r in runs if r["agent"] == "claims"])))
                                   if per_transcript else None,
        },
        "attention": attention,
        "pipeline": {
            "by_state": Counter(t["state"] for t in trans),
            "by_source": Counter(t["source"] for t in trans),
            "drive_received": len(drive_trans),
            "last_drive_file": last_drive,
            "runs_30d": Counter((r["agent"], r["state"]) for r in runs),
        },
        "queue": {
            "by_type": Counter(q["item_type"] for q in open_q),
            "by_priority": Counter(q["priority"] for q in open_q),
            "decided_30d": Counter(q["state"] for q in queue if q["state"] not in ("pending", "in_review")),
        },
        "coverage": {"commodities": per_commodity.most_common(), "regulations": per_reg.most_common(),
                     "l2_covered": len(per_commodity), "l2_total": l2_total, "who": cov_who},
        "search": {
            "per_day": Counter(s["created_at"][:10] for s in searches),
            "paths": Counter(s["search_path"] for s in searches),
            "no_result": sum(1 for s in searches if not s["result_ids"]),
            "total_30d": len(searches),
            "latency_p50": lat[len(lat) // 2] if lat else None,
            "latency_p90": lat[int(len(lat) * 0.9)] if lat else None,
            "thumbs_up": sum(1 for s in rated if s["rating"] == 1),
            "thumbs_down": sum(1 for s in rated if s["rating"] == -1),
            "recent_down": [s["query"] for s in sorted(searches, key=lambda s: s["created_at"], reverse=True)
                            if s["rating"] == -1][:5],
            "users_30d": len({s.get("user_email") for s in searches if s.get("user_email")}),
            "evals": evals,
        },
        "ledger": {
            "resolved": len([c for c in fals if c["id"] in resolutions]),
            "outcomes": Counter(resolutions[c["id"]]["outcome"] for c in fals if c["id"] in resolutions),
            "claims": len(live_claims),
            "by_kind": Counter(c["kind"] for c in live_claims),
            "by_review": Counter(c["review_state"] for c in fals),
            "horizon_source": Counter(c["horizon_source"] for c in fals),
            "due": [{"Resolves by": c["horizon_end"], "Expert": names.get(c["expert_id"], "?"),
                     "Call": legacy.get(c["transcript_id"]), "Horizon": c["horizon_source"],
                     "Reviewed": c["review_state"],
                     "Outcome": (resolutions.get(c["id"]) or {}).get("outcome") or "",
                     "Claim": c["claim_text"]} for c in due],
        },
        "links": {
            "by_kind": Counter(l["kind"] for l in links if l["kind"] != "unrelated"),
            "pairs_checked": len(links),
            "contradictions_confirmed": sum(1 for l in links if l["kind"] == "contradicts" and l["review_state"] == "accepted"),
            "contradictions_rejected": sum(1 for l in links if l["kind"] == "contradicts" and l["review_state"] == "rejected"),
            "contradictions_open": len(open_contra),
            "unchecked": n_unchecked,
        },
        "failures": [{"When": r["started_at"][:16].replace("T", " "), "Step": r["agent"],
                      "Ref": (r["trigger_ref"] or "")[:12], "Error": (r["error"] or "")[:200]}
                     for r in sorted(runs, key=lambda r: r["started_at"], reverse=True)
                     if r["state"] == "failed"][:10],
    }
