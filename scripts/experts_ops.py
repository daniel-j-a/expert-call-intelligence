"""
Experts directory and profile (spec v0.2 §3.4, §3.5, §3.8, §4.6 adapted for Tier 1).

Expertise has two sides, kept side by side and never merged:
  from calls (demonstrated)  expert_coverage rows written by the pipeline from what the expert
                             discussed, plus how many of their claims are tagged with the area
  claimed                    set by an analyst, or proposed from a LinkedIn PDF / CV and approved
The gaps between them are flagged (spec §4.6): "claimed, not yet shown on a call" and "shown on
calls, not claimed".

Services (engagements.kind): direct = Expert Call call, opinion = Expert Opinion, counsel =
Expert Placement placement (senior expert embedded with a client 2-3 days a week, up to 12 months).
Role per engagement: lead_expert or respondent ("Regular"). Lead analyst: a team member.

LinkedIn: no scraping and no paid vendor yet. An analyst uploads the profile's "Save to PDF" export
or a CV; Haiku reads it into proposed changes; nothing is written until the analyst approves.
fetch_vendor() is the placeholder for Surfe / ScrapIn (spec §4.1: only experts already in the
database, enforced in code).
"""

import json
import os
import re
from collections import Counter, defaultdict
from datetime import date, datetime, timezone

SERVICE = {"direct": "Expert Call", "opinion": "Expert Opinion", "counsel": "Expert Placement",
           "internal": "Internal", "discovery": "Discovery (customer research)"}
CLIENT_SERVICES = ["direct", "opinion", "counsel"]
ROLE = {"lead_expert": "Lead expert", "respondent": "Regular"}
STATUS = {"scheduled": "Scheduled", "completed": "Completed", "active": "Active (placement under way)",
          "cancelled": "Cancelled", "no_show": "No-show"}
LEVEL = {0: "0 · none", 1: "1 · working knowledge", 2: "2 · solid", 3: "3 · deep / recognised"}
CLAIMED_SOURCE = {"analyst": "Analyst", "cv": "CV", "linkedin": "LinkedIn", "self": "Expert said so", "vendor": "Vendor"}
KIND_LABEL = {"commodity": "Commodity", "derivative": "Product", "function": "Function",
              "value_chain_position": "Value chain", "thematic": "Theme", "region": "Region",
              "organisation_type": "Organisation type", "regulation_certification": "Regulation"}
KIND_ORDER = list(KIND_LABEL)
SHOWN_MIN_CLAIMS = 3          # "shown on calls" = 3+ tagged claims, or a profile tag with confidence >= 0.7
SHOWN_MIN_CONF = 0.7

_NONE = ["00000000-0000-0000-0000-000000000000"]


def _now():
    return datetime.now(timezone.utc).isoformat()


def _all(q):
    from ops_data import _all as a
    return a(q)


def analysts():
    """Team members for the lead-analyst picker: full addresses on the sign-in allowlist."""
    return sorted(r.strip() for r in os.environ.get("ALLOWED_EMAILS", "").split(",")
                  if "@" in r and not r.strip().startswith("@"))


def taxonomy(db):
    return {n["id"]: n for n in _all(db.table("taxonomy_nodes").select("id,kind,path,label,parent_id").eq("is_active", True))}


def _covers(node, tag):
    """Does a claim tagged `tag` count towards area `node`? Same node or anything under it
    (commodity and product paths share a prefix: 'Softs/Cocoa' covers 'Softs/Cocoa/Cocoa butter')."""
    same_family = (node["kind"] == tag["kind"]
                   or {node["kind"], tag["kind"]} <= {"commodity", "derivative"})
    return same_family and (tag["path"] == node["path"] or tag["path"].startswith(node["path"] + "/"))


# ---------------------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------------------

def load(db, include_synthetic=False, synthetic_only=False):
    """Everything the directory and profiles need, in a handful of queries."""
    experts = _all(db.table("experts").select("*").is_("deleted_at", "null"))
    experts = [e for e in experts if (e["is_synthetic"] if synthetic_only else (include_synthetic or not e["is_synthetic"]))]
    ids = {e["id"] for e in experts}
    orgs = {o["id"]: o["name"] for o in _all(db.table("organisations").select("id,name"))}
    nodes = taxonomy(db)
    cov = [c for c in _all(db.table("expert_coverage").select("*")) if c["expert_id"] in ids]
    ee = [x for x in _all(db.table("engagement_experts").select("*")) if x["expert_id"] in ids]
    eng = {g["id"]: g for g in _all(db.table("engagements").select("*"))}
    trans = _all(db.table("transcripts").select("id,engagement_id,legacy_interview_id,state,is_synthetic"))
    trans_by_eng = defaultdict(list)
    for t in trans:
        if t["engagement_id"]:
            trans_by_eng[t["engagement_id"]].append(t)
    claims = [c for c in _all(db.table("claims").select(
        "id,expert_id,engagement_id,transcript_id,claim_text,kind,is_falsifiable,horizon_end,horizon_source,"
        "review_state,observed_at,polarity").neq("review_state", "rejected")) if c["expert_id"] in ids]
    ctags = defaultdict(set)
    claim_ids = {c["id"] for c in claims}
    for r in _all(db.table("claim_taxonomy").select("claim_id,node_id")):
        if r["claim_id"] in claim_ids:
            ctags[r["claim_id"]].add(r["node_id"])
    try:
        emp = [r for r in _all(db.table("expert_employment_history").select("*")) if r["expert_id"] in ids]
    except Exception:                      # tier1_experts.sql not run yet
        emp = []
    try:
        links = _all(db.table("claim_links").select("id,from_claim_id,to_claim_id,kind,review_state")
                     .eq("kind", "contradicts").neq("review_state", "rejected"))
    except Exception:
        links = []
    try:
        res = {r["claim_id"]: r for r in _all(db.table("claim_resolutions").select("claim_id,outcome"))}
    except Exception:
        res = {}

    by_exp = {e["id"]: {**e, "org": orgs.get(e.get("current_org_id")), "coverage": [], "engagements": [],
                        "claims": [], "employment": [], "disagreements": 0} for e in experts}
    for c in cov:
        by_exp[c["expert_id"]]["coverage"].append(c)
    for x in ee:
        g = eng.get(x["engagement_id"])
        if g:
            by_exp[x["expert_id"]]["engagements"].append({**g, "role": x["role"],
                                                          "transcripts": trans_by_eng.get(g["id"], [])})
    claim_owner = {}
    for c in claims:
        c["tags"] = ctags.get(c["id"], set())
        c["resolution"] = res.get(c["id"])
        by_exp[c["expert_id"]]["claims"].append(c)
        claim_owner[c["id"]] = c["expert_id"]
    for l in links:
        for cid in (l["from_claim_id"], l["to_claim_id"]):
            if cid in claim_owner:
                by_exp[claim_owner[cid]]["disagreements"] += 1
    for r in emp:
        by_exp[r["expert_id"]]["employment"].append(r)
    for e in by_exp.values():
        e["areas"] = areas(e, nodes)
        e["summary"] = engagement_summary(e["engagements"])
        e["employment"] = merge_employment(e["employment"])
        e["engagements"].sort(key=_eng_sort_key, reverse=True)
    return {"experts": by_exp, "nodes": nodes, "orgs": orgs}


def merge_employment(rows):
    """One line per role: the same organisation and current/past status from several sources (a call
    mention, a hand entry, a LinkedIn PDF) is shown once, keeping the fullest details and all sources."""
    groups = {}
    for r in rows:
        key = (r["org_name"].strip().lower(), r["is_current"],
               "" if r["is_current"] else (r.get("ended_on") or "")[:4])
        groups.setdefault(key, []).append(r)
    out = []
    for g in groups.values():
        best = max(g, key=lambda r: (bool(r.get("started_on")), bool(r.get("title")), r["source"] != "transcript"))
        out.append({**best, "ids": [r["id"] for r in g], "sources": sorted({r["source"] for r in g}),
                    "source_refs": sorted({r["source_ref"] for r in g if r.get("source_ref") and r["source"] == "transcript"})})
    out.sort(key=lambda r: (not r["is_current"], -(int((r.get("ended_on") or "9999")[:4])),
                            -(int((r.get("started_on") or "0000")[:4]))))
    return out


def _eng_date(g):
    if g.get("scheduled_at"):
        return g["scheduled_at"][:10]
    return g.get("call_date") or g.get("start_on") or (g.get("created_at") or "")[:10]


def _eng_sort_key(g):
    return _eng_date(g) or ""


def areas(e, nodes):
    """One row per taxonomy area, with the 'from calls' and 'claimed' sides and a gap flag."""
    rows = {}

    def row(nid):
        n = nodes.get(nid)
        if not n:
            return None
        return rows.setdefault(nid, {"node_id": nid, "kind": n["kind"], "path": n["path"], "label": n["label"],
                                     "profile_conf": None, "evidence": None, "claims": 0, "last_discussed": None,
                                     "claimed_level": None, "claimed_source": None, "claimed_by": None,
                                     "claimed_note": None, "coverage_id": None})
    for c in e["coverage"]:
        r = row(c["node_id"])
        if not r:
            continue
        r["coverage_id"] = c["id"]
        if c.get("confidence") is not None:
            r["profile_conf"] = float(c["confidence"])
            r["evidence"] = c.get("evidence")
        r["claimed_level"] = c.get("claimed_level")
        r["claimed_source"] = c.get("claimed_source")
        r["claimed_by"] = c.get("claimed_by")
        r["claimed_note"] = c.get("claimed_note")
    # claims count towards an area if tagged with it or anything under it
    for c in e["claims"]:
        for t in c["tags"]:
            if t not in rows and t in nodes and nodes[t]["kind"] in ("commodity", "regulation_certification"):
                row(t)                       # commodities and regulations discussed but not in the profile
    for r in rows.values():
        n = nodes[r["node_id"]]
        hits = [c for c in e["claims"] if any(_covers(n, nodes[t]) for t in c["tags"] if t in nodes)]
        r["claims"] = len(hits)
        dates = [c["observed_at"] for c in hits if c.get("observed_at")]
        r["last_discussed"] = max(dates) if dates else None
        r["shown"] = r["claims"] >= SHOWN_MIN_CLAIMS or (r["profile_conf"] or 0) >= SHOWN_MIN_CONF
    # a claim on 'Cocoa' covers 'Cocoa › Cocoa'; something shown under 'Cocoa' shows 'Cocoa'
    assessed = any(r["claimed_level"] is not None for r in rows.values())
    for r in rows.values():
        n = nodes[r["node_id"]]
        up = [o for o in rows.values() if _covers(nodes[o["node_id"]], n)]       # self and ancestors
        down = [o for o in rows.values() if _covers(n, nodes[o["node_id"]])]     # self and descendants
        lv = [o["claimed_level"] for o in up if o["claimed_level"] is not None]
        r["claimed_effective"] = max(lv) if lv else None
        r["shown_effective"] = any(o["shown"] or o["profile_conf"] is not None for o in down)
        r["gap"] = gap(r, assessed)
    return sorted(rows.values(), key=lambda r: (KIND_ORDER.index(r["kind"]) if r["kind"] in KIND_ORDER else 99,
                                                -(r["claims"]), r["path"]))


NOT_FROM_CALLS = ("region", "organisation_type")   # calls don't produce these tags, so "never shown" means nothing


def gap(r, assessed=True):
    """Spec §4.6 divergence, for one area. 'Shown, not claimed' only once an analyst has assessed
    the expert (any claimed tag): before that, everything shown would be flagged."""
    lvl = r.get("claimed_effective", r.get("claimed_level"))
    shown = r.get("shown_effective", r.get("shown"))
    if (r.get("claimed_level") or 0) >= 2 and not shown and r["kind"] not in NOT_FROM_CALLS:
        return "claimed, not yet shown on a call"
    if assessed and r.get("shown") and lvl is None and r["kind"] not in ("thematic",) + NOT_FROM_CALLS:
        return "shown on calls, not claimed"
    return None


def engagement_summary(engs):
    out = {"completed": Counter(), "lead": Counter(), "scheduled": [], "active_counsel": [], "last": None, "first": None}
    today = date.today().isoformat()
    for g in engs:
        k, st = g["kind"], g.get("status") or "completed"
        if st == "completed":
            out["completed"][k] += 1
            if g["role"] == "lead_expert":
                out["lead"][k] += 1
            d = _eng_date(g)
            if d:
                out["last"] = max(out["last"] or d, d)
                out["first"] = min(out["first"] or d, d)
        elif st == "scheduled" and _eng_date(g) >= today:
            out["scheduled"].append(g)
        elif st == "active" and k == "counsel":
            out["active_counsel"].append(g)
    out["scheduled"].sort(key=_eng_date)
    return out


def directory_rows(E, nodes):
    rows = []
    for e in E.values():
        s = e["summary"]
        top = [a["label"] for a in e["areas"] if a["kind"] in ("commodity", "derivative") and (a["shown"] or a["claimed_level"])][:3]
        fn = [a["label"] for a in e["areas"] if a["kind"] == "function"][:2]
        rows.append({
            "id": e["id"], "Expert": e["full_name"] + (" (do not use)" if e.get("do_not_use") else ""),
            "Title": e.get("current_title") or "", "Organisation": e.get("org") or "",
            "Areas": ", ".join(top), "Function": ", ".join(fn),
            "Direct": s["completed"]["direct"], "Opinion": s["completed"]["opinion"],
            "Counsel": s["completed"]["counsel"] + len(s["active_counsel"]),
            "Discovery": s["completed"]["discovery"],
            "Last call": s["last"] or "", "Next": _eng_date(s["scheduled"][0]) if s["scheduled"] else "",
            "Forecasts": sum(1 for c in e["claims"] if c["is_falsifiable"]),
            "Disagreements": e["disagreements"],
            "Gaps": sum(1 for a in e["areas"] if a["gap"]),
            "Open to Counsel": bool(e.get("open_to_counsel")),
            "_synthetic": e["is_synthetic"], "_do_not_use": bool(e.get("do_not_use")),
            "_nodes": {a["node_id"] for a in e["areas"] if a["shown"] or a["claimed_level"] is not None or a["profile_conf"] is not None},
            "_kinds": {g["kind"] for g in e["engagements"]},
            "_engs": {(g["id"], g["kind"]) for g in e["engagements"] if (g.get("status") or "completed") in ("completed", "active")},
            "_text": " ".join([e["full_name"], e.get("current_title") or "", e.get("org") or "",
                               " ".join(a["label"] for a in e["areas"])]).lower(),
        })
    return rows


def descendants(nodes, nid):
    """A node and everything under it, for filters ('Softs' matches an expert tagged 'Softs/Cocoa')."""
    n = nodes[nid]
    return {k for k, m in nodes.items() if _covers(n, m) or k == nid}


# ---------------------------------------------------------------------------------------
# Edits (each records who and when)
# ---------------------------------------------------------------------------------------

EXPERT_FIELDS = ("current_title", "seniority", "country_code", "city", "linkedin_url", "languages", "analyst_notes",
                 "do_not_use", "do_not_use_reason", "open_to_counsel")


def save_expert(db, expert_id, fields, by, org_name=None):
    row = {k: v for k, v in fields.items() if k in EXPERT_FIELDS}
    if "linkedin_url" in row and row["linkedin_url"]:
        u = row["linkedin_url"].strip()
        if not re.match(r"^https?://([a-z]+\.)?linkedin\.com/in/[^/\s]+/?$", u):
            raise ValueError("LinkedIn link should look like https://www.linkedin.com/in/<name>")
        row["linkedin_url"] = u
    if "country_code" in row:
        row["country_code"] = (row["country_code"] or "").strip().upper()[:2] or None
    if org_name is not None:
        row["current_org_id"] = org_id(db, org_name) if org_name.strip() else None
    row.update(updated_by=by, updated_at=_now())
    return db.table("experts").update(row).eq("id", expert_id).execute().data


def find_by_name(db, name):
    """Existing, non-deleted experts with this name (ignoring case and extra spaces)."""
    want = " ".join((name or "").lower().split())
    return [e for e in _all(db.table("experts").select("id,full_name,current_title,is_synthetic").is_("deleted_at", "null"))
            if " ".join(e["full_name"].lower().split()) == want]


def create_expert(db, name, fields, by, org_name=None, allow_duplicate=False, synthetic=False):
    """Add an expert by hand. No calls needed: they appear in the directory with whatever the analyst knows,
    and can be given areas, employment and engagements afterwards. Returns the new expert's id."""
    name = " ".join((name or "").split())
    if not name:
        raise ValueError("A name is required.")
    if not by:
        raise ValueError("Enter your name so the change records who made it.")
    twins = find_by_name(db, name)
    if twins and not allow_duplicate:
        t = twins[0]
        raise DuplicateExpert(t["id"], f"{t['full_name']}{', ' + t['current_title'] if t.get('current_title') else ''} "
                                       "is already in the directory.")
    new = db.table("experts").insert({"full_name": name, "is_active": True, "is_synthetic": synthetic}).execute().data[0]
    try:
        save_expert(db, new["id"], fields, by, org_name=org_name)
        if (org_name or "").strip():
            add_employment(db, new["id"], org_name, (fields.get("current_title") or None), None, None, True, by)
    except Exception:
        db.table("experts").delete().eq("id", new["id"]).execute()          # don't leave a half-made expert
        raise
    return new["id"]


class DuplicateExpert(ValueError):
    def __init__(self, expert_id, msg):
        super().__init__(msg)
        self.expert_id = expert_id


def org_id(db, name):
    name = name.strip()
    hit = db.table("organisations").select("id").ilike("name", name).execute().data
    if hit:
        return hit[0]["id"]
    return db.table("organisations").insert({"name": name}).execute().data[0]["id"]


def set_claimed(db, expert_id, node_id, level, source, by, note=None):
    if level not in LEVEL or source not in CLAIMED_SOURCE:
        raise ValueError("Pick a level 0-3 and a source.")
    row = {"expert_id": expert_id, "node_id": node_id, "claimed_level": level, "claimed_source": source,
           "claimed_by": by, "claimed_at": _now(), "claimed_note": (note or "").strip() or None, "updated_at": _now()}
    return db.table("expert_coverage").upsert(row, on_conflict="expert_id,node_id").execute().data


def clear_claimed(db, expert_id, node_id):
    """Remove the claimed side only. A row with nothing from calls left is deleted."""
    rows = db.table("expert_coverage").select("id,confidence").eq("expert_id", expert_id).eq("node_id", node_id).execute().data
    for r in rows:
        if r["confidence"] is None:
            db.table("expert_coverage").delete().eq("id", r["id"]).execute()
        else:
            db.table("expert_coverage").update({"claimed_level": None, "claimed_source": None, "claimed_by": None,
                                                "claimed_at": None, "claimed_note": None}).eq("id", r["id"]).execute()


def _d(s):
    """'2019', '2019-03' or '2019-03-01' -> ISO date (first of month/year); None if empty."""
    if not s:
        return None
    s = str(s).strip()
    if s.lower() in ("present", "current", "now", ""):
        return None
    m = re.match(r"^(\d{4})(?:-(\d{1,2}))?(?:-(\d{1,2}))?", s)
    if not m:
        raise ValueError(f"Date '{s}' should look like 2019, 2019-03 or 2019-03-01.")
    return date(int(m.group(1)), int(m.group(2) or 1), int(m.group(3) or 1)).isoformat()


def add_employment(db, expert_id, org_name, title, started_on, ended_on, is_current, by, source="manual", source_ref=None):
    if not (org_name or "").strip():
        raise ValueError("Organisation is required.")
    s, e = _d(started_on), _d(ended_on)
    if s and e and e < s:
        raise ValueError("End date is before start date.")
    row = {"expert_id": expert_id, "org_name": org_name.strip(), "org_id": org_id(db, org_name),
           "title": (title or "").strip() or None, "started_on": s, "ended_on": None if is_current else e,
           "is_current": bool(is_current), "source": source, "source_ref": source_ref, "created_by": by}
    return db.table("expert_employment_history").insert(row).execute().data[0]


def delete_employment(db, row_ids):
    ids = [row_ids] if isinstance(row_ids, str) else list(row_ids)
    db.table("expert_employment_history").delete().in_("id", ids).execute()


def backfill_employment(db):
    """Current and past employers named on calls -> employment history (source 'transcript').
    No Claude calls. Safe to re-run: one transcript row per expert and organisation."""
    trans = _all(db.table("transcripts").select("id,engagement_id,profile_jsonb,legacy_interview_id"))
    ee = {}
    for x in _all(db.table("engagement_experts").select("engagement_id,expert_id")):
        ee.setdefault(x["engagement_id"], x["expert_id"])
    have = {(r["expert_id"], r["org_name"].lower()) for r in
            _all(db.table("expert_employment_history").select("expert_id,org_name"))}
    rows = []
    for t in trans:
        exp = ee.get(t["engagement_id"])
        p = t["profile_jsonb"] or {}
        if not exp:
            continue
        title = (p.get("expert") or {}).get("title")
        for c in (p.get("taxonomy") or {}).get("companies") or []:
            rel = c.get("relationship")
            if rel not in ("Current Employer", "Past Employer") or not c.get("company_name"):
                continue
            key = (exp, c["company_name"].strip().lower())
            if key in have:
                continue
            have.add(key)
            rows.append({"expert_id": exp, "org_name": c["company_name"].strip(),
                         "title": title if rel == "Current Employer" else None,
                         "is_current": rel == "Current Employer", "source": "transcript",
                         "source_ref": t["legacy_interview_id"], "created_by": "backfill"})
    if rows:
        db.table("expert_employment_history").insert(rows).execute()
    return len(rows)


def save_engagement(db, fields, experts, by, engagement_id=None):
    """Create or update an engagement. experts: [(expert_id, role)]. Returns the engagement id."""
    kind = fields.get("kind")
    if kind not in SERVICE:
        raise ValueError("Pick a service.")
    status = fields.get("status") or "completed"
    if status not in STATUS:
        raise ValueError("Unknown status.")
    if not experts:
        raise ValueError("Add at least one expert.")
    if sum(1 for _, r in experts if r == "lead_expert") > 1:
        raise ValueError("Only one lead expert per engagement.")
    if kind == "counsel":
        if not fields.get("start_on"):
            raise ValueError("A Counsel placement needs a start date.")
        if fields.get("end_on") and fields["end_on"] < fields["start_on"]:
            raise ValueError("End date is before start date.")
        if fields.get("start_on") and fields.get("end_on"):
            months = (date.fromisoformat(str(fields["end_on"])) - date.fromisoformat(str(fields["start_on"]))).days / 30.4
            if months > 12.5:
                raise ValueError("Counsel placements run up to 12 months.")
        dpw = fields.get("days_per_week")
        if dpw is not None and not (0.5 <= float(dpw) <= 5):
            raise ValueError("Days per week should be between 0.5 and 5.")
    elif not (fields.get("call_date") or fields.get("scheduled_at")):
        raise ValueError("Give the call date.")
    row = {k: (str(v) if isinstance(v, (date, datetime)) else v) for k, v in fields.items()
           if k in ("kind", "status", "call_date", "scheduled_at", "duration_min", "lead_analyst", "client_name",
                    "start_on", "end_on", "days_per_week", "notes", "title")}
    row["updated_at"] = _now()
    if engagement_id:
        db.table("engagements").update(row).eq("id", engagement_id).execute()
        db.table("engagement_experts").delete().eq("engagement_id", engagement_id).execute()
    else:
        row["created_by"] = by
        engagement_id = db.table("engagements").insert(row).execute().data[0]["id"]
    db.table("engagement_experts").insert([{"engagement_id": engagement_id, "expert_id": x, "role": r}
                                           for x, r in experts]).execute()
    return engagement_id


def delete_engagement(db, engagement_id):
    """Only engagements without a transcript (added by hand or from the calendar)."""
    if db.table("transcripts").select("id").eq("engagement_id", engagement_id).execute().data:
        raise ValueError("This engagement has a transcript; it can't be deleted here.")
    db.table("engagements").delete().eq("id", engagement_id).execute()


# ---------------------------------------------------------------------------------------
# LinkedIn PDF / CV import (and the vendor placeholder)
# ---------------------------------------------------------------------------------------

IMPORT_VERSION = "expert-import@v1"
MAX_DOC_CHARS = 30000

IMPORT_SYSTEM = """You read an expert's LinkedIn profile export (PDF) or CV and propose updates to
their record in an expert-network database. Only use what the document says; never guess.

- employment: every role, newest first. Dates as YYYY-MM or YYYY; empty if not given.
  is_current only when the document says Present / current.
- expertise: areas the document shows the person knows, mapped ONLY to paths from the
  taxonomy list provided (copy the path exactly; skip anything that doesn't fit). Level:
  3 = led or specialised in it for years; 2 = worked in it directly; 1 = adjacent exposure.
  Give a short evidence quote or paraphrase from the document for each.
- Prefer the most specific path that the document supports. At most 15 expertise items.
- languages: as written (e.g. "French", "Portuguese"). country_code: ISO 3166 alpha-2.
- If the document isn't a CV or profile, return empty lists and say so in notes."""

IMPORT_TOOL = {
    "name": "propose_profile_update",
    "description": "Proposed updates to the expert's record, read from the document.",
    "input_schema": {
        "type": "object",
        "properties": {
            "full_name": {"type": "string"},
            "headline": {"type": "string"},
            "current_title": {"type": "string"},
            "current_org": {"type": "string"},
            "city": {"type": "string"},
            "country_code": {"type": "string"},
            "languages": {"type": "array", "items": {"type": "string"}},
            "employment": {"type": "array", "items": {"type": "object", "properties": {
                "org_name": {"type": "string"}, "title": {"type": "string"},
                "started_on": {"type": "string"}, "ended_on": {"type": "string"},
                "is_current": {"type": "boolean"}}, "required": ["org_name"]}},
            "expertise": {"type": "array", "items": {"type": "object", "properties": {
                "kind": {"type": "string", "enum": KIND_ORDER}, "path": {"type": "string"},
                "level": {"type": "integer", "enum": [1, 2, 3]}, "evidence": {"type": "string"}},
                "required": ["kind", "path", "level"]}},
            "notes": {"type": "string"},
        },
        "required": ["employment", "expertise"],
    },
}


def document_text(name, data):
    """Text from an uploaded PDF, .docx or .txt."""
    low = (name or "").lower()
    if low.endswith(".pdf"):
        import io
        from pypdf import PdfReader
        text = "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(data)).pages)
    elif low.endswith(".docx"):
        import io
        import docx
        text = "\n".join(p.text for p in docx.Document(io.BytesIO(data)).paragraphs)
    elif low.endswith(".txt"):
        text = data.decode("utf-8", errors="ignore")
    else:
        raise ValueError("Upload a PDF (LinkedIn 'Save to PDF' or a CV), a .docx or a .txt file.")
    text = re.sub(r"[ \t]+", " ", text).strip()
    if len(text) < 80:
        raise ValueError("Couldn't read text from this file (is it a scanned image?).")
    return text[:MAX_DOC_CHARS]


def taxonomy_menu(nodes):
    by_kind = defaultdict(list)
    for n in nodes.values():
        by_kind[n["kind"]].append(n["path"])
    return "\n".join(f"[{k}]\n" + "\n".join(sorted(by_kind[k])) for k in KIND_ORDER if by_kind.get(k))


def read_document(db, expert, name, data, source, by):
    """One Haiku call -> a pending expert_imports row (nothing applied). Returns (import row, cost)."""
    from llm import MODEL, cost_usd, forced_tool_call
    from pipeline import Runs
    assert_known_expert(db, expert["id"])
    nodes = taxonomy(db)
    text = document_text(name, data)
    runs = Runs(db)
    run = runs.start("expert_import", IMPORT_VERSION, expert["id"], MODEL)
    try:
        out, usage = forced_tool_call(
            IMPORT_TOOL, f"Expert on record: {expert['full_name']}\n\nTaxonomy paths:\n{taxonomy_menu(nodes)}"
                         f"\n\n--- Document ({source}) ---\n{text}",
            system=IMPORT_SYSTEM, max_tokens=4000)
    except Exception as e:
        runs.end(run, "failed", error=f"{type(e).__name__}: {e}")
        raise
    proposed, dropped = clean_proposal(out, nodes)
    proposed["dropped_tags"] = dropped
    runs.end(run, "succeeded", usage, f"{len(dropped)} tag(s) not in taxonomy, dropped" if dropped else None)
    row = db.table("expert_imports").insert({"expert_id": expert["id"], "source": source, "file_name": name,
                                             "proposed": proposed, "agent_run_id": run[0], "created_by": by}).execute().data[0]
    return row, cost_usd(usage)


def clean_proposal(out, nodes):
    """Fail closed: expertise must map to an existing taxonomy path; dates must parse."""
    by_path = {(n["kind"], n["path"]): nid for nid, n in nodes.items()}
    by_path_any = {}
    for nid, n in nodes.items():
        by_path_any.setdefault(n["path"].lower(), nid)
    tags, dropped = [], []
    for x in out.get("expertise") or []:
        nid = by_path.get((x.get("kind"), x.get("path"))) or by_path_any.get((x.get("path") or "").lower())
        if not nid:
            dropped.append(x.get("path"))
            continue
        if nid in {t["node_id"] for t in tags}:
            continue
        lvl = x.get("level") if x.get("level") in (1, 2, 3) else 1
        tags.append({"node_id": nid, "path": nodes[nid]["path"], "kind": nodes[nid]["kind"], "level": lvl,
                     "evidence": (x.get("evidence") or "")[:300]})
    jobs = []
    for j in out.get("employment") or []:
        if not (j.get("org_name") or "").strip():
            continue
        try:
            s, e = _d(j.get("started_on")), _d(j.get("ended_on"))
        except ValueError:
            s, e = None, None
        jobs.append({"org_name": j["org_name"].strip()[:200], "title": (j.get("title") or "").strip()[:200] or None,
                     "started_on": s, "ended_on": None if j.get("is_current") else e, "is_current": bool(j.get("is_current"))})
    cc = (out.get("country_code") or "").strip().upper()
    prop = {k: (out.get(k) or "").strip()[:200] or None for k in ("full_name", "headline", "current_title", "current_org", "city")}
    prop.update(country_code=cc if re.fullmatch(r"[A-Z]{2}", cc) else None,
                languages=[l.strip() for l in out.get("languages") or [] if l and l.strip()][:10],
                employment=jobs[:30], expertise=tags[:15], notes=(out.get("notes") or "")[:500] or None)
    return prop, dropped


def apply_import(db, imp, expert, choose, by):
    """Write the parts the analyst ticked. choose: {"fields": [...], "jobs": [i...], "tags": [i...]}.
    Claimed tags never overwrite a level an analyst set by hand."""
    p = imp["proposed"]
    src = {"linkedin_pdf": "linkedin", "cv": "cv", "vendor": "vendor"}[imp["source"]]
    fields = {}
    for f in choose.get("fields", []):
        if f == "languages":
            fields["languages"] = sorted(set((expert.get("languages") or []) + p.get("languages", [])))
        elif f in ("current_title", "city", "country_code") and p.get(f):
            fields[f] = p[f]
    org = p.get("current_org") if "current_org" in choose.get("fields", []) else None
    if fields or org:
        save_expert(db, expert["id"], fields, by, org_name=org)
    have = {(r["org_name"].lower(), (r.get("title") or "").lower()) for r in expert.get("employment", [])}
    cur_orgs = {r["org_name"].lower() for r in expert.get("employment", []) if r["is_current"]}
    n_jobs = 0
    for i in choose.get("jobs", []):
        j = p["employment"][i]
        if (j["org_name"].lower(), (j.get("title") or "").lower()) in have or (j["is_current"] and j["org_name"].lower() in cur_orgs):
            continue
        add_employment(db, expert["id"], j["org_name"], j.get("title"), j.get("started_on"), j.get("ended_on"),
                       j.get("is_current"), by, source=imp["source"], source_ref=str(imp["id"]))
        n_jobs += 1
    current = {a["node_id"]: a for a in expert.get("areas", [])}
    n_tags = 0
    for i in choose.get("tags", []):
        t = p["expertise"][i]
        cur = current.get(t["node_id"])
        if cur and cur.get("claimed_source") == "analyst":       # an analyst's judgement is never overwritten
            continue
        set_claimed(db, expert["id"], t["node_id"], t["level"], src, by, note=f"from {imp['file_name'] or imp['source']}: {t.get('evidence') or ''}"[:300])
        n_tags += 1
    db.table("experts").update({"enriched_at": _now()}).eq("id", expert["id"]).execute()
    db.table("expert_imports").update({"state": "applied", "decided_by": by, "decided_at": _now()}).eq("id", imp["id"]).execute()
    return {"fields": len(fields) + (1 if org else 0), "jobs": n_jobs, "tags": n_tags}


def discard_import(db, import_id, by):
    db.table("expert_imports").update({"state": "discarded", "decided_by": by, "decided_at": _now()}).eq("id", import_id).execute()


def pending_imports(db, expert_id):
    try:
        return db.table("expert_imports").select("*").eq("expert_id", expert_id).eq("state", "pending") \
            .order("created_at", desc=True).execute().data
    except Exception:
        return []


def assert_known_expert(db, expert_id):
    """Spec §4.1: enrichment only for experts already in the database. An exception, not a comment."""
    if not db.table("experts").select("id").eq("id", expert_id).execute().data:
        raise PermissionError(f"Enrichment refused: {expert_id} is not an expert in the database.")


class VendorNotConfigured(RuntimeError):
    pass


def fetch_vendor(db, expert):
    """Placeholder for Surfe / ScrapIn lookup by LinkedIn URL. When a vendor is chosen: call it here,
    map its response to the same shape as clean_proposal(), and insert an expert_imports row with
    source 'vendor'. The approve screen then works unchanged."""
    assert_known_expert(db, expert["id"])
    if not os.environ.get("ENRICHMENT_API_KEY"):
        raise VendorNotConfigured("No enrichment vendor configured (ENRICHMENT_API_KEY). "
                                  "Use LinkedIn's 'Save to PDF' and upload it instead.")
    raise VendorNotConfigured("Enrichment vendor adapter not written yet.")
