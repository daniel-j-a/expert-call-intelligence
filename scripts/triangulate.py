#!/usr/bin/env python3
"""
Disagreement spotting (spec v0.2 §4.4 Triangulation, Tier 1 version).

For each claim: find up to 15 related claims from OTHER experts (claim_link_candidates in
tier1_triangulation.sql: shared commodity or regulation, or close in meaning; same world,
synthetic with synthetic; said within 24 months), then one Haiku call classifies every pair:
corroborates, contradicts, refines, supersedes, duplicates or unrelated. Results go to
claim_links (each pair once, either direction). Contradictions go to the review queue as
leads, priority 2 when confident (>= 0.7), else 3.

Discovery calls (customer research about the service, not market intelligence) are skipped.

Spec departure: Tier 1 runs on every live claim, not only reviewer-accepted ones, because
the real claims haven't been reviewed yet. A reviewer confirms or rejects each contradiction.

Automatic: pipeline.run_once() calls sweep() after every Inbox run, so new calls are checked
within 15 minutes. Capped per run (TRIANGULATE_MAX_CLAIMS, default 80; TRIANGULATE_MAX_USD,
default $0.10); the rest waits for the next run. TRIANGULATE=0 turns it off.

Cost: one call per claim with candidates, about $0.0005 on Haiku 5.5.

Usage:
  python3 scripts/triangulate.py --calls SYN007 SYN008 SYN009    claims from these calls
  python3 scripts/triangulate.py --real [--limit=N]              every live real claim
  python3 scripts/triangulate.py --sweep [--limit=N]             only claims not yet checked (what the pipeline runs)
  add --dry-run to count candidates and estimate cost without calling Claude
"""

import json
import os
import sys

from llm import MODEL, cost_usd, forced_tool_call, load_env

VERSION = "triangulation@v2-tier1"
KINDS = ["corroborates", "contradicts", "refines", "supersedes", "duplicates", "unrelated"]
QUEUE_MIN_CONFIDENCE = 0.7

SYSTEM = """You compare pairs of expert claims from an expert-network intelligence ledger and
classify their relationship. You get one claim (A) and a numbered list of claims by OTHER
experts; classify A against each of them.

For each pair, output exactly one of:
- corroborates: independently supports the same conclusion
- contradicts: cannot both be true as stated
- refines: same direction but adds precision, condition, or scope
- supersedes: same subject, later observation, materially different reading
- duplicates: same substance, no added information
- unrelated: no meaningful relationship

Two rules that matter most:

DIFFERENT SCOPE IS NOT CONTRADICTION. "Argentine crush margins compressed in Q1" and
"Brazilian crush margins expanded in Q1" are unrelated, not contradictory. Check region,
commodity, time window and value chain position before calling a contradiction.

TIME MATTERS. A claim from 18 months ago and one from last week describing different
conditions are usually "supersedes", not "contradicts" - the world changed. Reserve
"contradicts" for claims about the same subject and the same period.

Opinions can contradict opinions. A hedged forecast still contradicts an opposite forecast
about the same thing and period.

Give a confidence 0-1 and a one-sentence rationale citing the specific point of tension
or agreement. Where you classify "contradicts" with confidence above 0.7, also state what
observation would settle it; otherwise leave settle_by empty. Classify every candidate."""

TOOL = {
    "name": "record_links",
    "description": "Record the relationship between claim A and each candidate claim.",
    "input_schema": {
        "type": "object",
        "properties": {
            "links": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "candidate": {"type": "integer", "description": "Candidate number from the list"},
                        "kind": {"type": "string", "enum": KINDS},
                        "confidence": {"type": "number"},
                        "rationale": {"type": "string"},
                        "settle_by": {"type": "string"},
                    },
                    "required": ["candidate", "kind", "confidence", "rationale", "settle_by"],
                },
            }
        },
        "required": ["links"],
    },
}

FIELDS = ("id,claim_text,kind,polarity,subject_entity,quantity_value,quantity_unit,horizon_start,horizon_end,"
          "observed_at,expert_id,engagement_id,transcript_id")


def _describe(c, expert, said_on, tags):
    bits = [f"said {said_on or 'date unknown'}", f"kind: {c['kind']}"]
    if c.get("polarity"):
        bits.append(c["polarity"])
    if c.get("horizon_end"):
        bits.append(f"horizon {c.get('horizon_start') or '?'} to {c['horizon_end']}")
    if tags:
        bits.append("tags: " + ", ".join(sorted(tags)[:6]))
    who = expert.get("current_title") or "expert"
    return f"{c['claim_text']}  [{'; '.join(bits)}; source: {who}]"


class Context:
    """Claims, experts, call dates and subject tags, loaded once per run."""

    def __init__(self, db):
        from ops_data import _all
        self.db = db
        self.claims = {c["id"]: c for c in _all(db.table("claims").select(FIELDS))}
        self.experts = {e["id"]: e for e in _all(db.table("experts").select("id,full_name,current_title"))}
        self.dates = {g["id"]: g["call_date"] for g in _all(db.table("engagements").select("id,call_date"))}
        nodes = {n["id"]: n for n in _all(db.table("taxonomy_nodes").select("id,kind,path,label"))}
        self.tags = {}
        for r in _all(db.table("claim_taxonomy").select("claim_id,node_id")):
            n = nodes.get(r["node_id"])
            if n and n["kind"] in ("commodity", "derivative", "regulation_certification"):
                self.tags.setdefault(r["claim_id"], set()).add(n["label"])

    def describe(self, cid):
        c = self.claims[cid]
        return _describe(c, self.experts.get(c["expert_id"]) or {},
                         c.get("observed_at") or self.dates.get(c["engagement_id"]), self.tags.get(cid))


def discovery_claim_ids(db):
    """Claims from discovery calls (customer research about the service itself): not market
    intelligence, so not triangulated. Two people describing their own firms differently is not
    a disagreement. Not cached: the pipeline adds calls while a container stays warm."""
    from ops_data import _all
    eng = {g["id"] for g in _all(db.table("engagements").select("id,kind")) if g["kind"] == "discovery"}
    return {c["id"] for c in _all(db.table("claims").select("id,engagement_id")) if c["engagement_id"] in eng}


def candidates(db, claim_id, skip=frozenset()):
    # discovery calls are also left out in SQL; filtered here too for databases running the older function
    rows = db.rpc("claim_link_candidates", {"p_claim": claim_id}).execute().data or []
    return [r for r in rows if r["claim_id"] not in skip]


def classify(ctx, claim_id, cands):
    lines = [f"Claim A: {ctx.describe(claim_id)}", "", "Candidates (other experts):"]
    lines += [f"{i}. {ctx.describe(c['claim_id'])}" for i, c in enumerate(cands, 1)]
    out, usage = forced_tool_call(TOOL, "\n".join(lines), system=SYSTEM, max_tokens=3000)
    by_num = {}
    for x in out.get("links") or []:
        try:
            n = int(x["candidate"])
        except (KeyError, TypeError, ValueError):
            continue
        if 1 <= n <= len(cands) and x.get("kind") in KINDS:
            by_num[n] = x
    return by_num, usage


def triangulate(db, ctx, runs, claim_id, skip=frozenset()):
    """Classify one claim against its candidates; returns (links written, cost).
    Every check leaves a 'triangulation' agent_runs row (trigger_ref = claim id), including
    claims with nothing to compare, so the sweep knows the claim has been checked."""
    run = runs.start("triangulation", VERSION, claim_id, MODEL)
    try:
        cands = candidates(db, claim_id, skip)
    except Exception as e:
        runs.end(run, "failed", error=f"candidates: {type(e).__name__}: {e}")
        raise
    if not cands:
        runs.end(run, "succeeded")
        return [], 0.0
    try:
        by_num, usage = classify(ctx, claim_id, cands)
    except Exception as e:
        runs.end(run, "failed", error=f"{type(e).__name__}: {e}")
        raise
    missing = [i for i in range(1, len(cands) + 1) if i not in by_num]
    rows = []
    for n, x in by_num.items():
        conf = max(0.0, min(1.0, float(x.get("confidence") or 0)))
        rows.append({"from_claim_id": claim_id, "to_claim_id": cands[n - 1]["claim_id"], "kind": x["kind"],
                     "confidence": round(conf, 3), "rationale": (x.get("rationale") or "")[:1000] or None,
                     "settle_by": (x.get("settle_by") or "").strip()[:500] or None, "agent_run_id": run[0]})
    written = db.table("claim_links").insert(rows).execute().data if rows else []
    for r in written:
        if r["kind"] == "contradicts":
            db.table("review_queue").upsert({
                "item_type": "claim_link", "item_id": r["id"],
                "priority": 2 if float(r["confidence"] or 0) >= QUEUE_MIN_CONFIDENCE else 3,
                "reason": f"Experts disagree (confidence {float(r['confidence'] or 0):.2f}): {r['rationale'] or ''}"[:500],
            }, on_conflict="item_type,item_id", ignore_duplicates=True).execute()
    runs.end(run, "succeeded" if not missing else "failed", usage,
             f"{len(missing)} candidate(s) not classified: {missing}" if missing else None)
    return written, cost_usd(usage)


LIVE_STATES = ("review", "live")      # transcripts whose claims are compared (not quarantined, rejected or in flight)


def claim_ids_for(db, calls=None, real=False, skip=None):
    from ops_data import _all
    trans = _all(db.table("transcripts").select("id,legacy_interview_id,is_synthetic,state"))
    if calls:
        tids = {t["id"] for t in trans if t["legacy_interview_id"] in calls}
    elif real:
        tids = {t["id"] for t in trans if not t["is_synthetic"] and t["state"] in LIVE_STATES}
    else:
        tids = {t["id"] for t in trans if t["state"] in LIVE_STATES}
    rows = _all(db.table("claims").select("id,transcript_id,created_at").neq("review_state", "rejected"))
    skip = discovery_claim_ids(db) if skip is None else skip
    rows.sort(key=lambda r: r["created_at"])                     # oldest first, so a backlog drains in order
    return [r["id"] for r in rows if r["transcript_id"] in tids and r["id"] not in skip]


def unchecked(db, skip=None):
    """Live claims with no successful triangulation run yet: new calls, claims re-extracted when
    a file was reprocessed (new ids), and earlier failures."""
    from ops_data import _all
    skip = discovery_claim_ids(db) if skip is None else skip
    done = {r["trigger_ref"] for r in _all(db.table("agent_runs").select("trigger_ref")
                                           .eq("agent", "triangulation").eq("state", "succeeded"))}
    return [c for c in claim_ids_for(db, skip=skip) if c not in done]


def sweep(db, runs=None, max_claims=None, max_cost=None):
    """Check every unchecked claim, within a per-run cap. Called by the pipeline after each Inbox
    run (every 15 minutes on Modal); what's left over is picked up next time. Errors on one claim
    are recorded and skipped, never raised."""
    max_claims = max_claims or int(os.environ.get("TRIANGULATE_MAX_CLAIMS", "80"))
    max_cost = max_cost or float(os.environ.get("TRIANGULATE_MAX_USD", "0.10"))
    skip = discovery_claim_ids(db)
    todo = unchecked(db, skip)
    out = {"step": "disagreements", "unchecked": len(todo), "checked": 0, "failed": 0, "links": {},
           "new_contradictions": 0, "cost_usd": 0.0}
    if not todo:
        return out
    if runs is None:
        from pipeline import Runs
        runs = Runs(db)
    ctx = Context(db)
    for cid in todo[:max_claims]:
        if out["cost_usd"] >= max_cost:
            break
        try:
            written, cost = triangulate(db, ctx, runs, cid, skip)
        except Exception as e:
            out["failed"] += 1
            print(f"  disagreements: {cid[:8]} failed: {type(e).__name__}: {str(e)[:120]}")
            continue
        out["checked"] += 1
        out["cost_usd"] += cost
        for r in written:
            out["links"][r["kind"]] = out["links"].get(r["kind"], 0) + 1
    out["new_contradictions"] = out["links"].get("contradicts", 0)
    out["left"] = len(todo) - out["checked"] - out["failed"]
    out["cost_usd"] = round(out["cost_usd"], 4)
    return out


def main():
    load_env()
    from db import admin
    from pipeline import Runs
    db = admin()
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    limit = next((int(a.split("=")[1]) for a in sys.argv if a.startswith("--limit=")), None)
    if "--calls" in sys.argv:
        ids = claim_ids_for(db, calls=set(args))
    elif "--real" in sys.argv:
        ids = claim_ids_for(db, real=True)
    elif "--sweep" in sys.argv:
        print(json.dumps(sweep(db, max_claims=limit)))
        return
    else:
        sys.exit(__doc__)
    ids = ids[:limit] if limit else ids
    print(f"{VERSION}: {len(ids)} claim(s) to check")

    if "--dry-run" in sys.argv:
        skip = discovery_claim_ids(db)
        n = [len(candidates(db, i, skip)) for i in ids]
        calls = sum(1 for x in n if x)
        # measured on the synthetic run: ~1,400 input + ~70 output tokens per candidate-heavy call
        print(f"claims with candidates: {calls}, pairs: {sum(n)} (pairs already checked are skipped; "
              f"later claims will have fewer). Rough upper bound: ${calls * 0.0006:.2f}")
        return

    ctx, runs, skip = Context(db), Runs(db), discovery_claim_ids(db)
    total, counts = 0.0, {}
    for i, cid in enumerate(ids, 1):
        try:
            written, cost = triangulate(db, ctx, runs, cid, skip)
        except Exception as e:
            print(f"  {cid[:8]}: failed: {type(e).__name__}: {str(e)[:120]}")
            continue
        total += cost
        for r in written:
            counts[r["kind"]] = counts.get(r["kind"], 0) + 1
        if i % 25 == 0:
            print(f"  {i}/{len(ids)}  ${total:.4f}  {json.dumps(counts)}")
    print(f"done: {json.dumps(counts)}  Claude cost ${total:.4f}")


if __name__ == "__main__":
    main()
