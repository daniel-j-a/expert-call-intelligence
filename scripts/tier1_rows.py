"""
Row builders shared by the one-off migration (migrate_tier1.py) and the Drive pipeline
(pipeline.py), so a transcript turns into the same rows whichever way it arrives.

All functions are pure: they take extraction output plus ids and return row dicts. Nothing
here talks to the database.
"""

import uuid


def new_id():
    return str(uuid.uuid4())


def tag_to_key(tag_id):
    """'commodity:Oilseeds > Palm Oil' -> ('commodity', 'Oilseeds/Palm Oil')"""
    prefix, _, value = tag_id.partition(":")
    kind = {"commodity": "commodity", "regulation": "regulation_certification", "function": "function",
            "thematic": "thematic", "value_chain": "value_chain_position"}.get(prefix)
    return (kind, value.replace(" > ", "/")) if kind else None


def coverage_rows(profile, expert_id, transcript_id, tax_ids, node):
    """Demonstrated coverage from a profile extraction's taxonomy block (expert calls only).
    tax_ids: {(kind, path): id}. node(kind, path) -> id or None (records unmapped)."""
    t = profile.get("taxonomy") or {}
    com = t.get("commodities") or {}
    fn = t.get("functions") or {}
    l1s = [x["category"] for x in com.get("level_1_categories", [])]
    items = [("commodity", x["category"], x) for x in com.get("level_1_categories", [])]
    for x in com.get("level_2_commodities", []):
        l1 = next((a for a in l1s if ("commodity", f"{a}/{x['commodity']}") in tax_ids), None)
        items.append(("commodity", f"{l1}/{x['commodity']}" if l1 else x["commodity"], x))
    for x in com.get("level_3_derivatives", []):
        hit = next((p for (k, p) in tax_ids if k == "derivative" and p.split("/")[-1] == x["derivative"]
                    and p.split("/")[0] in l1s), None)
        items.append(("derivative", hit or x["derivative"], x))
    for key, field in (("tier_1", "function"), ("tier_2", "function"), ("thematics", "thematic")):
        for x in fn.get(key, []):
            items.append((field, x[field], x))
    for x in (t.get("value_chain") or {}).get("stages", []):
        items.append(("value_chain_position", x["stage"], x))
    for r in t.get("regulations_certifications") or []:
        if r != "Other":
            items.append(("regulation_certification", r, {}))

    rows, seen = [], set()
    for k, pth, x in items:
        nid = node(k, pth)
        if nid and nid not in seen:
            seen.add(nid)
            rows.append({"id": new_id(), "expert_id": expert_id, "node_id": nid,
                         "confidence": x.get("confidence"),
                         "evidence": (x.get("evidence") or "")[:500] or None,
                         "source_transcript_id": transcript_id})
    return rows


def claim_rows(result, *, transcript_id, expert_id, engagement_id, run_id, call_date, node):
    """Claims, their taxonomy links and review-queue items from a VALID claim extraction."""
    claims, links, queue = [], [], []
    language = (result.get("language") or "en")[:2]
    for c in result["claims"]:
        cid = new_id()
        q = c.get("quantity") or {}
        claims.append({
            "id": cid, "transcript_id": transcript_id, "expert_id": expert_id, "engagement_id": engagement_id,
            "claim_text": c["claim_text"], "verbatim_span": c.get("verbatim_span"),
            "kind": c["kind"], "is_falsifiable": c["is_falsifiable"], "polarity": c.get("polarity"),
            "stated_confidence": c.get("stated_confidence"), "subject_entity": c.get("subject_entity"),
            "quantity_value": q.get("value"), "quantity_unit": q.get("unit"), "quantity_basis": q.get("basis"),
            "horizon_start": c.get("horizon_start"), "horizon_end": c.get("horizon_end"),
            "horizon_source": c.get("horizon_source"), "observed_at": call_date,
            "language": language, "sensitivity": c.get("sensitivity", "standard"),
            "extraction_confidence": c.get("extraction_confidence"), "agent_run_id": run_id})
        tagged = set()
        for tg in c.get("tags", []):
            k = tag_to_key(tg["id"])
            nid = node(*k) if k else None
            if nid and nid not in tagged:
                tagged.add(nid)
                links.append({"claim_id": cid, "node_id": nid,
                              "weight": round(min(max(tg["weight"], 0), 1), 3)})
        if c["is_falsifiable"]:
            queue.append({"item_type": "claim", "item_id": cid, "priority": 2,
                          "reason": "Falsifiable claim: confirm it is a real forecast and check its horizon"
                                    + (" (inferred)" if c.get("horizon_source") == "inferred" else "")})
    return claims, links, queue


def failed_extraction_queue_item(transcript_id, problems):
    return {"item_type": "extraction", "item_id": transcript_id, "priority": 2,
            "reason": "Claim extraction failed validation: " + "; ".join(problems)[:300]}


def flagged_profile_queue_item(transcript_id, notes):
    return {"item_type": "transcript", "item_id": transcript_id, "priority": 3,
            "reason": "Flagged at profile extraction: " + (notes or "")[:250]}


def interviews_record(interview_id, profile, *, source_name, model, usage_cost, schema_valid,
                      taxonomy_valid, status):
    """Row for the legacy `interviews` table, so the current search app sees new calls too.
    Same flattening as load_silver.extract_interview_record."""
    expert = profile.get("expert") or {}
    t = profile.get("taxonomy") or {}
    com = t.get("commodities") or {}
    fn = t.get("functions") or {}
    qf = profile.get("quality_flags") or {}

    def pick(items, field):
        vals = [i[field] for i in items or [] if i.get(field)]
        return vals or None

    rec = {
        "interview_id": interview_id, "bronze_source": source_name,
        "expert_name": expert.get("name"), "expert_title": expert.get("title"),
        "expert_seniority": expert.get("seniority"), "expert_organization": expert.get("organization"),
        "extraction_status": status, "api_model": model, "api_cost_usd": usage_cost,
        "avg_taxonomy_confidence": qf.get("avg_taxonomy_confidence"),
        "manual_review_needed": bool(qf.get("manual_review_needed")),
        "schema_valid": schema_valid, "taxonomy_valid": taxonomy_valid,
        "extraction_ambiguities": qf.get("extraction_ambiguities"),
        "commodity_l1": pick(com.get("level_1_categories"), "category"),
        "commodity_l2": pick(com.get("level_2_commodities"), "commodity"),
        "commodity_l3": pick(com.get("level_3_derivatives"), "derivative"),
        "value_chain_stages": pick((t.get("value_chain") or {}).get("stages"), "stage"),
        "functions_tier_1": pick(fn.get("tier_1"), "function"),
        "functions_tier_2": pick(fn.get("tier_2"), "function"),
        "functions_thematics": pick(fn.get("thematics"), "thematic"),
        "company_names": pick(t.get("companies"), "company_name"),
        "regulations_certifications": t.get("regulations_certifications") or None,
        "extraction_jsonb": profile,
    }
    return {k: v for k, v in rec.items() if v is not None}
