#!/usr/bin/env python3
"""
Rebuild experts.search_doc and experts.profile_embedding where they're missing.

Five synthetic experts (SYN001-SYN005) were migrated from the prototype before these fields
existed, so hybrid search couldn't find them (it only mattered once demo mode searched synthetic
calls). Uses exactly what the pipeline uses: create_expert_profile_text + format_interview_notes
from each of the expert's transcripts, and one Voyage embedding per expert. No Claude calls.

SYN001-SYN005 also had no extracted profile (profile_jsonb); --extract-missing runs the
pipeline's profile step on stored transcript text first (one Haiku call each, about $0.003).
It only fills transcripts.profile_jsonb: expert names, titles and tags are left alone.

Usage: python3 scripts/rebuild_search_docs.py [--dry-run] [--all] [--extract-missing]
  --all   rebuild every expert, not only those missing a field
"""

import sys

from llm import MODEL, load_env

load_env()

from db import admin                                                   # noqa: E402
from ops_data import _all                                              # noqa: E402
from migrate_tier1 import embed_batch                                  # noqa: E402
from search_common import create_expert_profile_text, format_interview_notes   # noqa: E402
from tier1_rows import interviews_record                               # noqa: E402


def extract_missing(db, dry):
    from llm import cost_usd
    from pipeline import PROFILE_TOOL, PROFILE_VERSION, Runs, conform, extract_profile, with_retries
    todo = [t for t in _all(db.table("transcripts").select("id,legacy_interview_id,source_filename,text,profile_jsonb,state"))
            if not t["profile_jsonb"] and (t["text"] or "").strip() and t["state"] in ("review", "live")]
    print(f"{len(todo)} transcript(s) without a profile: {', '.join(t['legacy_interview_id'] for t in todo)}")
    if dry or not todo:
        return
    runs, total = Runs(db), 0.0
    for t in todo:
        run = runs.start("profile", PROFILE_VERSION, t["id"], MODEL)
        try:
            profile, usage = with_retries(extract_profile, t["legacy_interview_id"], t["source_filename"] or "", t["text"])
            profile, shape = conform(profile, PROFILE_TOOL["input_schema"])
        except Exception as e:
            runs.end(run, "failed", error=str(e))
            print(f"  {t['legacy_interview_id']}: failed: {e}")
            continue
        runs.end(run, "succeeded" if not shape else "failed", usage, "; ".join(shape) or None)
        db.table("transcripts").update({"profile_jsonb": profile}).eq("id", t["id"]).execute()
        total += cost_usd(usage)
        print(f"  {t['legacy_interview_id']}: profile extracted{' (shape: ' + shape[0] + ')' if shape else ''}")
    print(f"profile extraction cost ${total:.4f}")


def main():
    db = admin()
    if "--extract-missing" in sys.argv:
        extract_missing(db, "--dry-run" in sys.argv)
    experts = _all(db.table("experts").select("id,full_name,search_doc,profile_embedding").is_("deleted_at", "null"))
    todo = experts if "--all" in sys.argv else [e for e in experts if not e["search_doc"] or not e["profile_embedding"]]
    ee = _all(db.table("engagement_experts").select("engagement_id,expert_id"))
    trans = _all(db.table("transcripts").select("legacy_interview_id,engagement_id,source_filename,profile_jsonb,created_at"))
    by_eng = {}
    for t in trans:
        if t["engagement_id"] and t["profile_jsonb"]:
            by_eng.setdefault(t["engagement_id"], []).append(t)

    rows = []
    for e in todo:
        ts = sorted((t for x in ee if x["expert_id"] == e["id"] for t in by_eng.get(x["engagement_id"], [])),
                    key=lambda t: t["created_at"])
        if not ts:
            print(f"  {e['full_name']}: no transcript with a profile, skipped")
            continue
        texts, notes = [], []
        for t in ts:
            iv = interviews_record(t["legacy_interview_id"], t["profile_jsonb"], source_name=t["source_filename"] or "",
                                   model=MODEL, usage_cost=0, schema_valid=True, taxonomy_valid=True, status="success")
            texts.append(create_expert_profile_text(iv))
            notes.append(format_interview_notes(t["profile_jsonb"].get("research_context") or {}))
        profile_text = texts[-1]                       # latest call's profile, as the pipeline would leave it
        rows.append((e, profile_text, profile_text + "\n" + "\n".join(n for n in notes if n)))
    print(f"{len(rows)} expert(s) to rebuild: {', '.join(e['full_name'] for e, _, _ in rows)}")
    if "--dry-run" in sys.argv or not rows:
        return
    vecs = embed_batch([p for _, p, _ in rows])
    for (e, _, doc), v in zip(rows, vecs):
        db.table("experts").update({"search_doc": doc, "profile_embedding": v}).eq("id", e["id"]).execute()
    print("done")


if __name__ == "__main__":
    main()
