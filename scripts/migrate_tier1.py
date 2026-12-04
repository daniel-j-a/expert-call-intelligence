#!/usr/bin/env python3
"""
Load the prototype into the Tier 1 schema (tier1_schema.sql).

  taxonomy_nodes   commodity_taxonomy.json (L1, L2, L3) + functions, thematics, value chain,
                   regulations, all with stable ids
  organisations,   from the 21 silver extractions (and the fictional synthetic experts,
  experts          flagged is_synthetic). Experts get the existing profile embedding and a
                   search_doc (profile + interview notes) for keyword search.
  engagements,     one per call. kind = 'direct' for expert calls, 'discovery' for discovery
  transcripts      calls (from claim extraction's call_type; 'other' counts as discovery).
  expert_coverage  tags from expert calls only (spec v0.2 C5: discovery interest isn't expertise)
  claims,          from pilot/claims/*.json; one agent_runs row per extraction. An invalid
  claim_taxonomy   extraction is not written (fail closed): it goes to the review queue.
  review_queue     falsifiable claims (priority 2), invalid extractions (2), transcripts the
                   profile extraction flagged (3)

Re-runnable: rows are matched on natural keys (taxonomy kind+path, organisation name, expert
name+organisation, transcript legacy id) and keep their ids; claims and their queue items are
replaced per transcript. The existing `interviews` table is only read.

Usage:
  python3 scripts/migrate_tier1.py --dry-run    # build everything, print counts, write nothing
  python3 scripts/migrate_tier1.py              # write (needs SUPABASE_SECRET_KEY in .env)

Cost: no Claude calls. Voyage embeddings for the claims (a few requests, free tier).
"""

import hashlib
import json
import sys
import time
from pathlib import Path

import requests

from llm import load_env
from extract_claims import call_date_from_name, FUNCTIONS, THEMATICS, VALUE_CHAIN, REGULATIONS
from tier1_rows import (new_id, tag_to_key, coverage_rows, claim_rows,  # noqa: F401 (tag_to_key re-exported)
                        failed_extraction_queue_item, flagged_profile_queue_item)

ROOT = Path(__file__).resolve().parent.parent
DRY = "--dry-run" in sys.argv
SKIP_L2 = {"Organic"}


# ---------------------------------------------------------------------------
# Taxonomy
# ---------------------------------------------------------------------------

def build_taxonomy(existing):
    """existing: {(kind, path): id}. Returns list of rows (parents before children)."""
    rows = []

    def add(kind, path, label, parent=None):
        key = (kind, path)
        row = {"id": existing.get(key) or new_id(), "kind": kind, "path": path, "label": label,
               "parent_id": parent}
        existing[key] = row["id"]
        rows.append(row)
        return row["id"]

    tax = json.loads((ROOT / "commodity_taxonomy.json").read_text())["taxonomy"]
    for l1, l2s in tax.items():
        l1_id = add("commodity", l1, l1)
        for l2, l3s in l2s.items():
            if l2.startswith("All ") or l2 in SKIP_L2:
                continue
            l2_id = add("commodity", f"{l1}/{l2}", l2, l1_id)
            for l3 in l3s:
                if isinstance(l3, str) and not l3.startswith("All "):
                    add("derivative", f"{l1}/{l2}/{l3}", l3, l2_id)
    for f in FUNCTIONS:
        add("function", f, f)
    for t in THEMATICS:
        add("thematic", t, t)
    for v in VALUE_CHAIN:
        add("value_chain_position", v, v)
    for r in REGULATIONS:
        add("regulation_certification", r, r)
    return rows


# ---------------------------------------------------------------------------
# Embeddings (Voyage, batched, waits out the free-tier rate limit)
# ---------------------------------------------------------------------------

def embed_batch(texts):
    import os
    key = os.environ.get("VOYAGE_API_KEY")
    if not key:
        raise RuntimeError("VOYAGE_API_KEY missing")
    out = []
    for i in range(0, len(texts), 128):
        batch = texts[i:i + 128]
        for attempt in range(6):
            r = requests.post("https://api.voyageai.com/v1/embeddings",
                              headers={"Authorization": f"Bearer {key}"},
                              json={"input": batch, "model": "voyage-3-lite"}, timeout=120)
            if r.status_code != 429:
                break
            time.sleep(25 * (attempt + 1))
        r.raise_for_status()
        out += [d["embedding"] for d in sorted(r.json()["data"], key=lambda d: d["index"])]
    return out


# ---------------------------------------------------------------------------
# Plan
# ---------------------------------------------------------------------------

def load_existing(db):
    if db is None:
        return {}, {}, {}, {}
    tax = {(r["kind"], r["path"]): r["id"] for r in
           db.table("taxonomy_nodes").select("id,kind,path").execute().data}
    orgs = {r["name"]: r["id"] for r in db.table("organisations").select("id,name").execute().data}
    experts = {(r["full_name"], r["current_org_id"]): r["id"] for r in
               db.table("experts").select("id,full_name,current_org_id").execute().data}
    trans = {r["legacy_interview_id"]: r for r in
             db.table("transcripts").select("id,legacy_interview_id,engagement_id").execute().data}
    return tax, orgs, experts, trans


def plan(db):
    from generate_embeddings import create_expert_profile_text
    from search_common import format_interview_notes

    tax_ids, org_ids, expert_ids, trans_existing = load_existing(db)
    P = {k: [] for k in ["taxonomy_nodes", "organisations", "experts", "engagements",
                         "engagement_experts", "transcripts", "expert_coverage", "agent_runs",
                         "claims", "claim_taxonomy", "review_queue"]}
    P["taxonomy_nodes"] = build_taxonomy(tax_ids)
    unmapped = []

    def node(kind, path):
        nid = tax_ids.get((kind, path))
        if not nid:
            unmapped.append(f"{kind}:{path}")
        return nid

    def org(name):
        if not name:
            return None
        if name not in org_ids:
            org_ids[name] = new_id()
            P["organisations"].append({"id": org_ids[name], "name": name})
        return org_ids[name]

    # Interviews table: embeddings and the columns the profile text uses
    src = db if db is not None else __import__("rag_hybrid").supabase
    interviews = {r["interview_id"]: r for r in src.table("interviews").select(
        "interview_id, expert_name, expert_organization, expert_title, functions_tier_1, commodity_l1, "
        "commodity_l2, company_names, expert_seniority, regulations_certifications, embedding, "
        "research_context:extraction_jsonb->research_context").execute().data}

    claim_files = {p.stem: json.loads(p.read_text()) for p in (ROOT / "pilot" / "claims").glob("*.json")}
    bronze = {p.name.split("_")[0]: p for p in (ROOT / "bronze" / "raw").glob("EX*.txt")}
    plans = {p["id"]: p for p in json.loads((ROOT / "synthetic" / "plans.json").read_text())["transcripts"]}

    sources = []
    for sp in sorted((ROOT / "silver").glob("EX0*.json")):
        silver = json.loads(sp.read_text())
        tid = silver["interview_id"]
        sources.append(("real", tid, silver["data"], bronze[tid]))
    for sid, p in plans.items():
        path = ROOT / "synthetic" / "transcripts" / f"{sid}.txt"
        if path.exists():
            sources.append(("synthetic", sid, p, path))

    for origin, tid, data, path in sources:
        claims_rec = claim_files.get(tid)
        call_type = (claims_rec or {}).get("result", {}).get("call_type") or (
            data.get("call_type") if origin == "synthetic" else None)
        kind = "direct" if call_type == "expert" else "discovery"

        # Expert + organisation
        if origin == "real":
            e = data["expert"]
            name, org_name, title, seniority = e.get("name"), e.get("organization"), e.get("title"), e.get("seniority")
        else:
            name, _, rest = data["expert"].partition(",")
            org_name, title, seniority = None, rest.strip(), None
        org_id = org(org_name)
        ekey = (name, org_id)
        if ekey not in expert_ids:
            expert_ids[ekey] = new_id()
        iv = interviews.get(tid, {})
        notes = format_interview_notes(iv.get("research_context") or {}) if iv else ""
        emb = iv.get("embedding")
        if isinstance(emb, str):
            emb = json.loads(emb)
        expert = {"id": expert_ids[ekey], "full_name": name, "current_org_id": org_id,
                  "current_title": title, "seniority": seniority, "is_synthetic": origin == "synthetic",
                  "profile_embedding": emb,
                  "search_doc": (create_expert_profile_text(iv) + "\n" + notes) if iv else None}
        if not any(x["id"] == expert["id"] for x in P["experts"]):
            P["experts"].append(expert)

        # Engagement + transcript
        old = trans_existing.get(tid)
        eng_id = (old or {}).get("engagement_id") or new_id()
        trans_id = (old or {}).get("id") or new_id()
        raw = path.read_bytes()
        call_date = (call_date_from_name(path.name) if origin == "real" else data.get("call_date"))
        P["engagements"].append({"id": eng_id, "kind": kind, "call_date": call_date, "title": tid})
        P["engagement_experts"].append({"engagement_id": eng_id, "expert_id": expert["id"]})
        P["transcripts"].append({
            "id": trans_id, "engagement_id": eng_id, "legacy_interview_id": tid,
            "source": "bronze_import" if origin == "real" else "synthetic",
            "source_filename": path.name, "content_hash": hashlib.sha256(raw).hexdigest(),
            "language": ((claims_rec or {}).get("result", {}).get("language") or "en")[:2],
            "text": raw.decode("utf-8", errors="replace"),
            "profile_jsonb": data if origin == "real" else None,
            "state": "live" if origin == "real" else "review",
            "is_synthetic": origin == "synthetic"})

        # Coverage: expert calls only
        if origin == "real" and kind == "direct":
            P["expert_coverage"] += coverage_rows(data, expert["id"], trans_id, tax_ids, node)

        # Claims (fail closed on invalid extractions)
        if claims_rec:
            run_id = new_id()
            P["agent_runs"].append({
                "id": run_id, "agent": "claims", "version": claims_rec["prompt_version"],
                "model": claims_rec["model"], "trigger_ref": tid,
                "input_tokens": claims_rec["input_tokens"], "output_tokens": claims_rec["output_tokens"],
                "cost_usd": claims_rec["cost_usd"], "state": "succeeded" if claims_rec["valid"] else "failed",
                "error": "; ".join(claims_rec["problems"])[:2000] or None})
            if not claims_rec["valid"]:
                P["review_queue"].append(failed_extraction_queue_item(trans_id, claims_rec["problems"]))
            else:
                cl, links, queue = claim_rows(claims_rec["result"], transcript_id=trans_id,
                                              expert_id=expert["id"], engagement_id=eng_id, run_id=run_id,
                                              call_date=call_date, node=node)
                P["claims"] += cl
                P["claim_taxonomy"] += links
                P["review_queue"] += queue

        # Transcripts the profile extraction flagged
        if origin == "real" and (data.get("quality_flags") or {}).get("manual_review_needed"):
            P["review_queue"].append(flagged_profile_queue_item(trans_id, data["quality_flags"].get("notes")))

    return P, sorted(set(unmapped))


# ---------------------------------------------------------------------------
# Write
# ---------------------------------------------------------------------------

def write(db, P):
    from db import chunks
    trans_ids = [t["id"] for t in P["transcripts"]]

    # Replace claims + their queue items for these transcripts
    old_claims = []
    for ch in chunks(trans_ids, 50):
        old_claims += [r["id"] for r in db.table("claims").select("id").in_("transcript_id", ch).execute().data]
    for ch in chunks(old_claims + trans_ids, 100):
        db.table("review_queue").delete().in_("item_id", ch).execute()
    for ch in chunks(trans_ids, 50):
        db.table("claims").delete().in_("transcript_id", ch).execute()
        db.table("expert_coverage").delete().in_("source_transcript_id", ch).execute()

    def upsert(table, rows, conflict=None):
        for ch in chunks(rows):
            q = db.table(table).upsert(ch, on_conflict=conflict) if conflict else db.table(table).upsert(ch)
            q.execute()
        print(f"  {table}: {len(rows)}")

    upsert("taxonomy_nodes", P["taxonomy_nodes"], "kind,path")
    upsert("organisations", P["organisations"], "name")
    upsert("experts", P["experts"])
    upsert("engagements", P["engagements"])
    upsert("engagement_experts", P["engagement_experts"], "engagement_id,expert_id")
    upsert("transcripts", P["transcripts"], "legacy_interview_id")
    upsert("expert_coverage", P["expert_coverage"], "expert_id,node_id")
    upsert("agent_runs", P["agent_runs"])
    upsert("claims", P["claims"])
    upsert("claim_taxonomy", P["claim_taxonomy"], "claim_id,node_id")
    upsert("review_queue", P["review_queue"], "item_type,item_id")


def main():
    load_env()
    db = None
    if not DRY:
        from db import admin
        db = admin()
    P, unmapped = plan(db)

    if not DRY:
        print("Embedding claims (Voyage)...")
        vecs = embed_batch([c["claim_text"] for c in P["claims"]])
        for c, v in zip(P["claims"], vecs):
            c["embedding"] = v

    print("DRY RUN - nothing written" if DRY else "Writing:")
    if DRY:
        for k, v in P.items():
            print(f"  {k}: {len(v)}")
        kinds = {}
        for e in P["engagements"]:
            kinds[e["kind"]] = kinds.get(e["kind"], 0) + 1
        print(f"  engagement kinds: {kinds}")
        print(f"  experts with profile embedding: {sum(1 for e in P['experts'] if e['profile_embedding'])}")
        print(f"  falsifiable claims queued: {sum(1 for r in P['review_queue'] if r['item_type'] == 'claim')}")
    else:
        write(db, P)
    if unmapped:
        print(f"  Tags with no taxonomy node ({len(unmapped)}), skipped: {unmapped[:15]}")


if __name__ == "__main__":
    main()
