#!/usr/bin/env python3
"""
Demo data for the Experts page, on the SYNTHETIC experts only (fictional people, clients and
analysts). Fills in profile details, employment history, a few claimed-expertise tags (some
chosen to create gaps), and engagements of every kind: Expert Call (some scheduled, one
overdue without a transcript), Expert Opinion with a lead expert, and an active
Expert Placement placement. No Claude calls.

Safe to re-run: everything it adds is marked created_by / claimed_by = 'demo-seed' and is
replaced on each run. Refuses to touch any non-synthetic expert.

Usage: python3 scripts/seed_demo_experts.py
"""

from llm import load_env

load_env()

from db import admin            # noqa: E402
from ops_data import _all       # noqa: E402
import experts_ops as X         # noqa: E402

SEED = "demo-seed"

PROFILES = {   # call id -> profile fields, current org, past roles, claimed tags [(kind, path, level, source)]
    "SYN001": dict(title="Head of Trading", org="Lintas Nabati Trading", city="Medan", cc="ID",
                   langs=["Indonesian", "Malay", "English"], counsel=True, seniority="Director",
                   jobs=[("Sumatra Agro Refining", "Palm oil trader", "2011", "2018")],
                   tags=[("commodity", "Oilseeds/Palm Oil", 3, "analyst"), ("region", "Asia-Pacific/Indonesia", 3, "analyst"),
                         ("function", "Trading & Commercial", 3, "cv"), ("commodity", "Oilseeds/Soybean", 2, "cv")]),
    "SYN002": dict(title="Head of Cocoa Purchasing", org="Chocolaterie Varenne", city="Lyon", cc="FR",
                   langs=["French", "English"], counsel=True, seniority="Senior manager",
                   jobs=[("Maison Albret Chocolat", "Cocoa buyer", "2012", "2019")],
                   tags=[("commodity", "Cocoa", 3, "analyst"), ("regulation_certification", "EUDR", 2, "self"),
                         ("function", "Procurement & Sourcing", 3, "cv")]),
    "SYN004": dict(title="Senior Analyst", org="Visayas Oleo Research", city="Manila", cc="PH",
                   langs=["Filipino", "English"], seniority="Senior manager",
                   jobs=[("Pacific Copra Exporters", "Market analyst", "2014", "2020")],
                   tags=[("commodity", "Oilseeds/Coconut Oil", 3, "analyst"), ("commodity", "Oilseeds/Palm Kernel", 2, "analyst")]),
    "SYN005": dict(title="Head of Oils & Fats", org="Meridian Price Reporting", city="Singapore", cc="SG",
                   langs=["English"], seniority="Director",
                   jobs=[("Straits Commodity Brokers", "Vegetable oils broker", "2009", "2016")],
                   tags=[("commodity", "Oilseeds/Palm Oil", 3, "analyst"), ("thematic", "Capital Markets", 2, "cv")]),
    "SYN006": dict(title="Green Coffee Buyer", org="Serra Alta", city="São Paulo", cc="BR",
                   langs=["Portuguese", "English", "Spanish"], seniority="Manager",
                   jobs=[("Cafés Mantiqueira", "Quality and cupping lead", "2015", "2021")],
                   tags=[("commodity", "Coffee", 2, "cv"), ("commodity", "Cocoa", 2, "self")]),   # cocoa: a gap
    "SYN007": dict(title="Estate Operations Director", org="Kinabalu Plantations", city="Kota Kinabalu", cc="MY",
                   langs=["Malay", "English"], seniority="Director",
                   jobs=[("Borneo Estates Group", "Estate manager", "2010", "2019")],
                   tags=[("commodity", "Oilseeds/Palm Oil", 3, "analyst"), ("value_chain_position", "Primary Production", 3, "analyst"),
                         ("regulation_certification", "MSPO", 2, "self")]),
    "SYN008": dict(title="Managing Director", org="Akwaaba Cocoa Exports", city="Tema", cc="GH",
                   langs=["English", "Twi", "French"], counsel=True, seniority="Executive",
                   jobs=[("Ghana Cocoa Board (fictional)", "Quality control officer", "2005", "2013")],
                   tags=[("commodity", "Cocoa", 3, "analyst"), ("region", "Africa/Ghana", 3, "analyst"),
                         ("region", "Africa/Côte d'Ivoire", 2, "self")]),
    "SYN009": dict(title="Head of Origination", org="Cooperativa Sul de Minas", city="Varginha", cc="BR",
                   langs=["Portuguese", "English"], seniority="Director",
                   jobs=[("Exportadora Rio Verde", "Coffee trader", "2013", "2020")],
                   tags=[("commodity", "Coffee", 3, "analyst"), ("region", "Latin America/Brazil", 3, "analyst"),
                         ("function", "Procurement & Sourcing", 2, "cv")]),
}
NOTES = {
    "SYN001": "Strong on Indonesian export policy and levy mechanics; candid about trade flows. Good lead for palm Opinion work.",
    "SYN008": "Currently embedded with Albion Foods on cocoa sourcing (Counsel). Excellent on Ghana farmgate economics.",
    "SYN009": "Bearish on 2027/28 Brazil arabica; disagrees with Lucas. Useful pairing for an Opinion Note.",
}
# existing synthetic calls: lead analyst, client, role (fictional)
CALLS = {"SYN001": ("Marco", "Northbridge Capital", "lead_expert"), "SYN002": ("Sophie", "Albion Foods", "lead_expert"),
         "SYN004": ("Marco", "Northbridge Capital", "respondent"), "SYN005": ("Marco", "Northbridge Capital", "respondent"),
         "SYN006": ("Sophie", "Halden Partners", "respondent"), "SYN007": ("Marco", "Northbridge Capital", "respondent"),
         "SYN008": ("Sophie", "Albion Foods", "lead_expert"), "SYN009": ("Sophie", "Halden Partners", "lead_expert")}


def main():
    db = admin()
    trans = {t["legacy_interview_id"]: t for t in _all(db.table("transcripts").select("legacy_interview_id,engagement_id,is_synthetic"))
             if (t["legacy_interview_id"] or "").startswith("SYN")}
    ee = {x["engagement_id"]: x["expert_id"] for x in _all(db.table("engagement_experts").select("engagement_id,expert_id"))}
    experts = {e["id"]: e for e in _all(db.table("experts").select("id,full_name,is_synthetic"))}
    who = {}
    for cid, t in trans.items():
        xid = ee.get(t["engagement_id"])
        if xid:
            assert experts[xid]["is_synthetic"] and t["is_synthetic"], f"{cid}: refusing to seed a real expert"
            who[cid] = xid
    nodes = {(n["kind"], n["path"]): n["id"] for n in X.taxonomy(db).values()}

    # clear the previous seed
    syn_ids = list(who.values())
    for g in _all(db.table("engagements").select("id").eq("created_by", SEED)):
        db.table("engagements").delete().eq("id", g["id"]).execute()
    db.table("expert_employment_history").delete().eq("created_by", SEED).in_("expert_id", syn_ids).execute()
    for r in _all(db.table("expert_coverage").select("expert_id,node_id").eq("claimed_by", SEED)):
        X.clear_claimed(db, r["expert_id"], r["node_id"])

    # profiles, employment, claimed tags
    for cid, p in PROFILES.items():
        xid = who[cid]
        X.save_expert(db, xid, {"current_title": p["title"], "city": p["city"], "country_code": p["cc"], "languages": p["langs"],
                                "seniority": p["seniority"], "open_to_counsel": p.get("counsel", False),
                                "analyst_notes": NOTES.get(cid)}, SEED, org_name=p["org"])
        db.table("expert_employment_history").delete().eq("expert_id", xid).eq("source", "manual").eq("org_name", p["org"]).execute()
        X.add_employment(db, xid, p["org"], p["title"], p["jobs"][0][3], None, True, SEED)
        for org, title, s, e in p["jobs"]:
            X.add_employment(db, xid, org, title, s, e, False, SEED)
        for kind, path, lvl, src in p["tags"]:
            nid = nodes.get((kind, path))
            if not nid:
                print(f"  missing taxonomy node {kind}:{path}, skipped")
                continue
            X.set_claimed(db, xid, nid, lvl, src, SEED, note="demo data")

    # existing synthetic calls: analyst, client, role
    for cid, (analyst, client, role) in CALLS.items():
        g = trans[cid]["engagement_id"]
        db.table("engagements").update({"lead_analyst": analyst, "client_name": client, "status": "completed",
                                        "duration_min": 60}).eq("id", g).execute()
        db.table("engagement_experts").update({"role": role}).eq("engagement_id", g).execute()

    # new engagements
    S = lambda c: who[c]                                        # noqa: E731
    new = [
        ({"kind": "opinion", "status": "completed", "call_date": "2026-02-20", "lead_analyst": "Marco",
          "client_name": "Northbridge Capital", "title": "Opinion: Malaysian and Indonesian palm output 2026"},
         [(S("SYN001"), "lead_expert"), (S("SYN005"), "respondent"), (S("SYN007"), "respondent"), (S("SYN004"), "respondent")]),
        ({"kind": "opinion", "status": "completed", "call_date": "2026-12-01", "lead_analyst": "Sophie",
          "client_name": "Halden Partners", "title": "Opinion: Brazil 2027/28 arabica crop"},
         [(S("SYN009"), "lead_expert"), (S("SYN006"), "respondent")]),
        ({"kind": "counsel", "status": "active", "start_on": "2026-09-01", "end_on": "2027-06-30", "days_per_week": 2.5,
          "lead_analyst": "Sophie", "client_name": "Albion Foods", "title": "Counsel: cocoa sourcing transformation",
          "notes": "Monthly strategic review, first Tuesday"},
         [(S("SYN008"), "lead_expert")]),
        ({"kind": "direct", "status": "scheduled", "scheduled_at": "2026-12-12T15:00:00+00:00", "duration_min": 60,
          "lead_analyst": "Sophie", "client_name": "Halden Partners", "title": "Direct: arabica flowering follow-up"},
         [(S("SYN006"), "lead_expert")]),
        ({"kind": "direct", "status": "scheduled", "scheduled_at": "2026-12-09T09:30:00+00:00", "duration_min": 45,
          "lead_analyst": "Marco", "client_name": "Albion Foods", "title": "Direct: EUDR cocoa traceability"},
         [(S("SYN002"), "lead_expert")]),
        ({"kind": "direct", "status": "scheduled", "scheduled_at": "2026-12-01T08:00:00+00:00", "duration_min": 60,
          "lead_analyst": "Marco", "client_name": "Northbridge Capital", "title": "Direct: lauric oils outlook",
          "notes": "Call happened? No transcript yet"},
         [(S("SYN004"), "respondent")]),
    ]
    for fields, people in new:
        if fields.get("scheduled_at") and not fields.get("call_date"):
            fields["call_date"] = fields["scheduled_at"][:10]
        X.save_engagement(db, fields, people, SEED)
    print(f"seeded {len(PROFILES)} synthetic profiles and {len(new)} engagements")


if __name__ == "__main__":
    main()
