#!/usr/bin/env python3
"""
Drive pipeline (spec v0.2 section 14, Tier 1 step 4).

Picks up transcripts from the Drive Inbox folder and turns each one into Tier 1 rows:

  download -> convert to text -> dedupe (sha256 of the text) -> profile extraction (who, what
  they cover) -> claim extraction (+ call type) -> validate -> embed -> write -> move the file
  to Processed (or Quarantine)

Fail closed:
  - unsupported, empty or unreadable files go to Quarantine with a reason
  - a profile or claim extraction that fails validation is still stored, but the transcript
    is marked 'review' and a review_queue item says why; invalid claims are not written
  - an error (API down, timeout) leaves the file in Inbox for the next run; after 3 failed
    attempts it goes to Quarantine
Every step writes an agent_runs row (model, tokens, cost, latency, error).

Runs on Modal (modal_pipeline.py) on a schedule. Locally, for testing:
  python3 scripts/pipeline.py --list        # show what's in Inbox, change nothing (free)
  python3 scripts/pipeline.py               # process Inbox once (bills Claude, ~$0.01/transcript)
  python3 scripts/pipeline.py --local synthetic/transcripts/SYN007.txt ...   # same steps, files on disk

Credentials: GOOGLE_SERVICE_ACCOUNT_JSON (or secrets/drive-sa.json locally),
SUPABASE_SECRET_KEY, VOYAGE_API_KEY, ANTHROPIC_API_KEY.
"""

import hashlib
import io
import json
import os
import re
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path

import jsonschema

import extract_claims as ec
from llm import MODEL, cost_usd, forced_tool_call, load_env
from tier1_rows import (new_id, coverage_rows, claim_rows, failed_extraction_queue_item,
                        flagged_profile_queue_item, interviews_record)

ROOT = Path(__file__).resolve().parent.parent
PIPELINE_VERSION = "pipeline@tier1.1"
PROFILE_VERSION = "profile@v1-tier1"

load_env()
FOLDERS = {
    "inbox": os.environ.get("DRIVE_INBOX_ID", ""),
    "processed": os.environ.get("DRIVE_PROCESSED_ID", ""),
    "quarantine": os.environ.get("DRIVE_QUARANTINE_ID", ""),
}
MAX_ATTEMPTS = 3
MIN_CHARS = 1500           # shorter than this is not a real call transcript

MIME_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
MIME_GDOC = "application/vnd.google-apps.document"
MIME_TXT = "text/plain"


class Quarantine(Exception):
    """The file can't be processed as it is; a human needs to look at it."""


# ---------------------------------------------------------------------------
# Drive
# ---------------------------------------------------------------------------

class Drive:
    def __init__(self):
        from google.oauth2 import service_account
        from googleapiclient.discovery import build
        raw = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON")
        info = json.loads(raw) if raw else json.loads((ROOT / "secrets" / "drive-sa.json").read_text())
        creds = service_account.Credentials.from_service_account_info(
            info, scopes=["https://www.googleapis.com/auth/drive"])
        self.api = build("drive", "v3", credentials=creds, cache_discovery=False)

    def inbox(self):
        files, token = [], None
        while True:
            r = self.api.files().list(
                q=f"'{FOLDERS['inbox']}' in parents and trashed=false",
                fields="nextPageToken, files(id, name, mimeType, createdTime, size)",
                orderBy="createdTime", pageSize=100, pageToken=token).execute()
            files += r.get("files", [])
            token = r.get("nextPageToken")
            if not token:
                return files

    def download(self, f):
        from googleapiclient.http import MediaIoBaseDownload
        if f["mimeType"] == MIME_GDOC:
            req = self.api.files().export_media(fileId=f["id"], mimeType=MIME_TXT)
        else:
            req = self.api.files().get_media(fileId=f["id"])
        buf = io.BytesIO()
        dl = MediaIoBaseDownload(buf, req)
        done = False
        while not done:
            _, done = dl.next_chunk()
        return buf.getvalue()

    def move(self, file_id, to):
        self.api.files().update(fileId=file_id, addParents=FOLDERS[to],
                                removeParents=FOLDERS["inbox"], fields="id").execute()


class LocalFiles:
    """Same interface as Drive for files on disk (--local): used to load synthetic test calls
    through exactly the same steps. Nothing is moved; files stay where they are."""

    def __init__(self, paths):
        self.paths = [Path(p).resolve() for p in paths]

    def inbox(self):
        return [{"id": f"local:{p.name}", "name": p.name, "mimeType": MIME_TXT if p.suffix == ".txt" else MIME_DOCX,
                 "createdTime": datetime.fromtimestamp(p.stat().st_mtime, timezone.utc).isoformat(), "path": str(p)}
                for p in self.paths]

    def download(self, f):
        return Path(f["path"]).read_bytes()

    def move(self, file_id, to):
        print(f"  ({file_id}: would move to {to})")


# ---------------------------------------------------------------------------
# Convert
# ---------------------------------------------------------------------------

def to_text(f, raw):
    """Same output as convert_docx_to_txt.py for .docx, so a re-uploaded original dedupes
    against the transcript already in the database."""
    name = f["name"].lower()
    if f["mimeType"] == MIME_DOCX or name.endswith(".docx"):
        from docx import Document
        try:
            doc = Document(io.BytesIO(raw))
        except Exception as e:
            raise Quarantine(f"Could not open as Word document: {e}")
        text = "\n".join(p.text for p in doc.paragraphs if p.text.strip())
    elif f["mimeType"] in (MIME_TXT, MIME_GDOC) or name.endswith(".txt"):
        text = raw.decode("utf-8-sig", errors="replace").replace("\r\n", "\n")
    else:
        raise Quarantine(f"Unsupported file type ({f['mimeType']}). Upload .docx, .txt or a Google Doc.")
    if len(text.strip()) < MIN_CHARS:
        raise Quarantine(f"Too little text ({len(text.strip())} characters) to be a call transcript")
    return text


def call_date_for(f, text):
    m = re.search(r"Date:\s*(\d{4}-\d{2}-\d{2})", text[:400])       # synthetic header
    if m:
        return m.group(1), "header"
    d = ec.call_date_from_name("EX000_" + f["name"].replace(" ", "_"))  # 00001_07012026_...
    if d:
        return d, "filename"
    return f["createdTime"][:10], "upload date"


def is_synthetic(f, text):
    return f["name"].upper().startswith("SYN") or text.startswith("[SYNTHETIC TEST TRANSCRIPT")


# ---------------------------------------------------------------------------
# Profile extraction (the former silver step, now as a forced tool call)
# ---------------------------------------------------------------------------

PROFILE_SCHEMA = json.loads((ROOT / "extraction_schema.json").read_text())
PROFILE_PROMPT = (ROOT / "extraction_prompt.md").read_text()
_TAX = json.loads((ROOT / "commodity_taxonomy.json").read_text())["taxonomy"]
L1 = set(_TAX)
L2 = {l2 for l2s in _TAX.values() for l2 in l2s if not l2.startswith("All")}
L3 = {l3 for l2s in _TAX.values() for l3s in l2s.values() if isinstance(l3s, list) for l3 in l3s}


def _tool_schema(s, is_properties=False):
    """The JSON schema minus keywords a tool input_schema doesn't need. Inside a `properties`
    map the keys are field names (e.g. expert.title), so nothing is stripped there."""
    if isinstance(s, dict):
        return {k: _tool_schema(v, k == "properties" and not is_properties) for k, v in s.items()
                if is_properties or k not in ("$schema", "title", "format")}
    if isinstance(s, list):
        return [_tool_schema(v) for v in s]
    return s


PROFILE_TOOL = {"name": "record_profile",
                "description": "Record the structured extraction for this interview.",
                "input_schema": _tool_schema(PROFILE_SCHEMA)}


def profile_problems(profile):
    problems = []
    try:
        jsonschema.validate(instance=profile, schema=PROFILE_SCHEMA)
    except jsonschema.ValidationError as e:
        problems.append(f"schema: {e.message[:200]}")
    com = (profile.get("taxonomy") or {}).get("commodities") or {}
    problems += [f"unknown L1 '{x.get('category')}'" for x in com.get("level_1_categories", [])
                 if x.get("category") not in L1]
    problems += [f"unknown L2 '{x.get('commodity')}'" for x in com.get("level_2_commodities", [])
                 if x.get("commodity") not in L2]
    problems += [f"unknown L3 '{x.get('derivative')}'" for x in com.get("level_3_derivatives", [])
                 if x.get("derivative") not in L3]
    return problems


def extract_profile(interview_id, source_name, text):
    user = (f"Extract structured data from this interview transcript.\n\nInterview ID: {interview_id}\n"
            f"Source file: {source_name}\n\nTRANSCRIPT:\n{text}\n\n"
            "Record the result with the record_profile tool.")
    return forced_tool_call(PROFILE_TOOL, user, system=PROFILE_PROMPT, max_tokens=16000)


def extract_claims(text, call_date):
    user = (f"Call date: {call_date}\n\n<tags>\n" + "\n".join(ec.ALLOWED_TAGS) + "\n</tags>\n\n"
            f"<transcript>\n{text}\n</transcript>")
    return forced_tool_call(ec.TOOL, user, system=ec.SYSTEM, max_tokens=16000)


def conform(value, schema, path="", issues=None):
    """Make tool output match its schema's shape. The model occasionally returns a nested object
    as a JSON string, or a bare string where a list should hold objects; downstream code would
    crash on those. JSON strings are decoded; anything that still has the wrong shape is
    dropped and reported (the transcript then goes to review instead of live)."""
    issues = [] if issues is None else issues
    types = schema.get("type")
    types = types if isinstance(types, list) else [types]
    if isinstance(value, str) and ("object" in types or "array" in types) and "string" not in types:
        try:
            value = json.loads(value, strict=False)   # strict=False: allows raw newlines in strings
        except ValueError:
            issues.append(f"{path or 'root'}: expected {types[0]}, got text")
            return None, issues
    if isinstance(value, dict) and "properties" in schema:
        return {k: (conform(v, schema["properties"][k], f"{path}.{k}", issues)[0]
                    if k in schema["properties"] else v) for k, v in value.items()}, issues
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        item_schema = schema["items"]
        out = []
        for i, v in enumerate(value):
            v, _ = conform(v, item_schema, f"{path}[{i}]", issues)
            if item_schema.get("type") == "object" and not isinstance(v, dict):
                issues.append(f"{path}[{i}]: dropped malformed item")
                continue
            out.append(v)
        return out, issues
    return value, issues


def with_retries(fn, *args, attempts=3):
    for i in range(attempts):
        try:
            return fn(*args)
        except Exception:
            if i == attempts - 1:
                raise
            time.sleep(5 * (i + 1))


# ---------------------------------------------------------------------------
# Database helpers
# ---------------------------------------------------------------------------

class Runs:
    """agent_runs rows: one per step, plus one 'pipeline' row per file attempt"""

    def __init__(self, db):
        self.db = db
        self.open = {}

    def start(self, agent, version, trigger_ref, model=None):
        rid = new_id()
        self.db.table("agent_runs").insert({"id": rid, "agent": agent, "version": version, "model": model,
                                            "trigger_ref": trigger_ref, "state": "running"}).execute()
        self.open[rid] = time.time()
        return rid, self.open[rid]

    def close_open(self, error):
        """A step that crashed part-way must not stay 'running' forever"""
        for rid, t0 in list(self.open.items()):
            self.end((rid, t0), "failed", error=error)

    def end(self, run, state="succeeded", usage=None, error=None):
        rid, t0 = run
        self.open.pop(rid, None)
        row = {"state": state, "ended_at": datetime.now(timezone.utc).isoformat(),
               "latency_ms": int((time.time() - t0) * 1000), "error": (error or None) and error[:2000]}
        if usage is not None:
            row.update(input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
                       cost_usd=round(cost_usd(usage), 6))
        self.db.table("agent_runs").update(row).eq("id", rid).execute()


def next_legacy_id(db, prefix):
    rows = db.table("transcripts").select("legacy_interview_id").like("legacy_interview_id", f"{prefix}%").execute().data
    nums = [int(m.group(1)) for r in rows if (m := re.match(rf"{prefix}(\d+)$", r["legacy_interview_id"] or ""))]
    return f"{prefix}{(max(nums) if nums else 0) + 1:03d}"


def taxonomy_index(db):
    rows, start = [], 0
    while True:
        page = db.table("taxonomy_nodes").select("id,kind,path").range(start, start + 999).execute().data
        rows += page
        if len(page) < 1000:
            return {(r["kind"], r["path"]): r["id"] for r in rows}
        start += 1000


def upsert_expert(db, profile, synthetic, profile_text, notes, embedding):
    e = profile.get("expert") or {}
    name = (e.get("name") or "").strip() or "Unknown expert"
    org_name = (e.get("organization") or "").strip() or None
    org_id = None
    if org_name:
        hit = db.table("organisations").select("id").eq("name", org_name).execute().data
        org_id = hit[0]["id"] if hit else new_id()
        if not hit:
            db.table("organisations").insert({"id": org_id, "name": org_name}).execute()
    q = db.table("experts").select("id,search_doc").eq("full_name", name)
    q = q.eq("current_org_id", org_id) if org_id else q.is_("current_org_id", "null")
    hit = q.execute().data
    doc = profile_text + "\n" + notes
    row = {"full_name": name, "current_org_id": org_id, "current_title": e.get("title"),
           "seniority": e.get("seniority"), "is_synthetic": synthetic,
           "profile_embedding": embedding,
           # A returning expert keeps the notes from earlier calls
           "search_doc": (hit[0]["search_doc"] + "\n" + notes) if hit and hit[0].get("search_doc") else doc}
    if hit:
        db.table("experts").update(row).eq("id", hit[0]["id"]).execute()
        return hit[0]["id"], False
    row["id"] = new_id()
    db.table("experts").insert(row).execute()
    return row["id"], True


# ---------------------------------------------------------------------------
# One file
# ---------------------------------------------------------------------------

def process(f, drive, db, runs, tax_ids):
    from migrate_tier1 import embed_batch
    from search_common import create_expert_profile_text, format_interview_notes

    tag = f"{f['name']} ({f['id'][:8]})"
    prior = db.table("agent_runs").select("id", count="exact").eq("agent", "pipeline") \
        .eq("trigger_ref", f["id"]).eq("state", "failed").execute().count or 0
    pipe = runs.start("pipeline", PIPELINE_VERSION, f["id"])
    trans_id = None
    try:
        raw = drive.download(f)
        text = to_text(f, raw)
        content_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()

        existing = db.table("transcripts").select("id,legacy_interview_id,state,engagement_id") \
            .eq("content_hash", content_hash).execute().data
        if existing and existing[0]["state"] in ("live", "review"):
            drive.move(f["id"], "processed")
            runs.end(pipe, error=f"duplicate of {existing[0]['legacy_interview_id']}, nothing written")
            return {"file": f["name"], "outcome": "duplicate", "of": existing[0]["legacy_interview_id"]}

        synthetic = is_synthetic(f, text)
        call_date, date_from = call_date_for(f, text)
        if existing:                                   # an earlier attempt stopped part-way: resume
            trans_id, legacy = existing[0]["id"], existing[0]["legacy_interview_id"]
            eng_id = existing[0]["engagement_id"] or new_id()
        else:
            m = re.match(r"(SYN\d{3})", f["name"].upper())
            legacy = m.group(1) if synthetic and m and not db.table("transcripts").select("id") \
                .eq("legacy_interview_id", m.group(1)).execute().data else next_legacy_id(db, "SYN" if synthetic else "EX")
            trans_id, eng_id = new_id(), new_id()
            db.table("transcripts").insert({
                "id": trans_id, "legacy_interview_id": legacy, "source": "drive", "source_file_id": f["id"],
                "source_filename": f["name"], "content_hash": content_hash, "text": text,
                "state": "extracting", "is_synthetic": synthetic}).execute()
        print(f"  {tag}: {legacy}, {len(text):,} chars, call date {call_date} (from {date_from})")

        # Profile
        prun = runs.start("profile", PROFILE_VERSION, trans_id, MODEL)
        try:
            profile, pusage = with_retries(extract_profile, legacy, f["name"], text)
            profile, shape = conform(profile, PROFILE_TOOL["input_schema"])
            if shape:   # malformed nesting is intermittent: one fresh attempt before review
                print(f"  {tag}: profile shape problem ({shape[0]}), retrying once")
                profile2, pusage2 = with_retries(extract_profile, legacy, f["name"], text)
                profile2, shape2 = conform(profile2, PROFILE_TOOL["input_schema"])
                pusage.input_tokens += pusage2.input_tokens
                pusage.output_tokens += pusage2.output_tokens
                if len(shape2) < len(shape):
                    profile, shape = profile2, shape2
        except Exception as e:
            runs.end(prun, "failed", error=str(e))
            raise
        pproblems = [f"shape: {s}" for s in shape] + profile_problems(profile)
        runs.end(prun, "succeeded" if not pproblems else "failed", pusage, "; ".join(pproblems) or None)

        # Claims
        crun = runs.start("claims", ec.PROMPT_VERSION, trans_id, MODEL)
        try:
            claims, cusage = with_retries(extract_claims, text, call_date)
        except Exception as e:
            runs.end(crun, "failed", error=str(e))
            raise
        claims, shape = conform(claims, ec.TOOL["input_schema"])
        # A tag that isn't in the taxonomy has nowhere to go, but it shouldn't cost the call all its claims
        # (one invented tag once discarded 30): drop the tag, keep the claim, and flag the call for review.
        dropped = []
        for c in claims.get("claims", []):
            bad = [t for t in c.get("tags", []) if t.get("id") not in ec.ALLOWED_SET]
            if bad:
                dropped += [t.get("id") for t in bad]
                c["tags"] = [t for t in c["tags"] if t not in bad]
        if dropped:
            pproblems.append(f"claim tag(s) not in the taxonomy were dropped, claims kept: {sorted(set(map(str, dropped)))[:5]}")
        cproblems = [f"shape: {s}" for s in shape] + ec.validate(claims)
        runs.end(crun, "succeeded" if not cproblems else "failed", cusage, "; ".join(cproblems) or None)

        call_type = claims.get("call_type")
        kind = "direct" if call_type == "expert" else "discovery"

        # Embeddings: expert profile + each claim (one Voyage request for both). The flat
        # profile record (old `interviews` row shape) is only used to build the profile text.
        iv = interviews_record(legacy, profile, source_name=f["name"], model=MODEL,
                               usage_cost=round(cost_usd(pusage), 6),
                               schema_valid=not any(p.startswith("schema") for p in pproblems),
                               taxonomy_valid=not any(p.startswith("unknown") for p in pproblems),
                               status="success" if not pproblems else "manual_review_needed")
        profile_text = create_expert_profile_text(iv)
        notes = format_interview_notes(profile.get("research_context") or {})
        claim_list = claims["claims"] if not cproblems else []
        erun = runs.start("embed", "voyage-3-lite", trans_id, "voyage-3-lite")
        vecs = embed_batch([profile_text] + [c["claim_text"] for c in claim_list])
        runs.end(erun)

        # Expert, engagement, transcript
        expert_id, _ = upsert_expert(db, profile, synthetic, profile_text, notes, vecs[0])
        db.table("engagements").upsert({"id": eng_id, "kind": kind, "call_date": call_date, "title": legacy}).execute()
        db.table("engagement_experts").upsert({"engagement_id": eng_id, "expert_id": expert_id},
                                              on_conflict="engagement_id,expert_id").execute()

        # Replace anything a partial earlier attempt wrote for this transcript
        old = [r["id"] for r in db.table("claims").select("id").eq("transcript_id", trans_id).execute().data]
        if old:
            db.table("review_queue").delete().in_("item_id", old).execute()
        db.table("review_queue").delete().eq("item_id", trans_id).execute()
        _drop_link_queue_items(db, trans_id)       # their claim_links go with the claims (on delete cascade)
        db.table("claims").delete().eq("transcript_id", trans_id).execute()
        _reset_coverage(db, trans_id)

        unmapped = []

        def node(k, p):
            nid = tax_ids.get((k, p))
            if not nid:
                unmapped.append(f"{k}:{p}")
            return nid

        queue = []
        if kind == "direct":
            cov = coverage_rows(profile, expert_id, trans_id, tax_ids, node)
            if cov:
                db.table("expert_coverage").upsert(cov, on_conflict="expert_id,node_id").execute()
        if cproblems:
            queue.append(failed_extraction_queue_item(trans_id, cproblems))
        else:
            rows, links, q = claim_rows(claims, transcript_id=trans_id, expert_id=expert_id,
                                        engagement_id=eng_id, run_id=crun[0], call_date=call_date, node=node)
            for r, v in zip(rows, vecs[1:]):
                r["embedding"] = v
            if rows:
                db.table("claims").insert(rows).execute()
            if links:
                db.table("claim_taxonomy").insert(links).execute()
            queue += q
        flags = profile.get("quality_flags") or {}
        if pproblems or flags.get("manual_review_needed"):
            queue.append(flagged_profile_queue_item(
                trans_id, "; ".join(pproblems) or flags.get("notes") or "manual review requested"))
        if queue:
            db.table("review_queue").upsert(queue, on_conflict="item_type,item_id").execute()

        state = "review" if (pproblems or cproblems or synthetic) else "live"
        db.table("transcripts").update({
            "engagement_id": eng_id, "language": (claims.get("language") or "en")[:2],
            "profile_jsonb": profile, "state": state, "quarantine_reason": None,
            "updated_at": datetime.now(timezone.utc).isoformat()}).eq("id", trans_id).execute()

        drive.move(f["id"], "processed")
        cost = cost_usd(pusage) + cost_usd(cusage)
        n_f = sum(c["is_falsifiable"] for c in claim_list)
        summary = {"file": f["name"], "outcome": state, "id": legacy, "call_type": call_type,
                   "claims": len(claim_list), "falsifiable": n_f, "cost_usd": round(cost, 4),
                   "problems": pproblems + cproblems, "unmapped_tags": sorted(set(unmapped))[:10]}
        runs.end(pipe, error=None if state == "live" else f"{state}: " + "; ".join(pproblems + cproblems)[:500])
        return summary

    except Quarantine as q:
        _quarantine(f, drive, db, trans_id, str(q))
        runs.end(pipe, "failed", error=f"quarantined: {q}")
        return {"file": f["name"], "outcome": "quarantined", "reason": str(q)}
    except Exception as e:
        import traceback
        runs.end(pipe, "failed", error=f"{type(e).__name__}: {e}\n{traceback.format_exc()[-1500:]}")
        runs.close_open(f"step interrupted: {type(e).__name__}: {str(e)[:300]}")
        if prior + 1 >= MAX_ATTEMPTS:
            reason = f"Failed {MAX_ATTEMPTS} times, last error: {type(e).__name__}: {str(e)[:300]}"
            _quarantine(f, drive, db, trans_id, reason)
            return {"file": f["name"], "outcome": "quarantined", "reason": reason}
        return {"file": f["name"], "outcome": "error, will retry",
                "attempt": prior + 1, "error": f"{type(e).__name__}: {str(e)[:300]}"}


def _reset_coverage(db, trans_id):
    """Before reprocessing: drop the 'from calls' coverage this transcript wrote, but keep any
    expertise an analyst claimed by hand on the same rows (tier1_experts.sql)."""
    try:
        db.table("expert_coverage").delete().eq("source_transcript_id", trans_id).is_("claimed_level", "null").execute()
        db.table("expert_coverage").update({"confidence": None, "evidence": None, "source_transcript_id": None}) \
            .eq("source_transcript_id", trans_id).execute()
    except Exception:                         # claimed_level column not there yet
        db.table("expert_coverage").delete().eq("source_transcript_id", trans_id).execute()


def _drop_link_queue_items(db, trans_id):
    """Review-queue items for disagreements involving this transcript's claims, before reprocessing."""
    cids = [c["id"] for c in db.table("claims").select("id").eq("transcript_id", trans_id).execute().data]
    try:
        for i in range(0, len(cids), 100):
            chunk = ",".join(cids[i:i + 100])
            lids = [l["id"] for l in db.table("claim_links").select("id")
                    .or_(f"from_claim_id.in.({chunk}),to_claim_id.in.({chunk})").execute().data]
            for j in range(0, len(lids), 100):
                db.table("review_queue").delete().eq("item_type", "claim_link").in_("item_id", lids[j:j + 100]).execute()
    except Exception as e:                    # claim_links not created yet
        print(f"  (skipped disagreement queue cleanup: {type(e).__name__})")


def _quarantine(f, drive, db, trans_id, reason):
    drive.move(f["id"], "quarantine")
    if trans_id:
        db.table("transcripts").update({"state": "quarantined", "quarantine_reason": reason[:1000]}) \
            .eq("id", trans_id).execute()
        db.table("review_queue").upsert({"item_type": "transcript", "item_id": trans_id, "priority": 1,
                                         "reason": f"Quarantined: {reason}"[:400]},
                                        on_conflict="item_type,item_id").execute()


# ---------------------------------------------------------------------------
# One run over the Inbox
# ---------------------------------------------------------------------------

def run_once(limit=None, local=None):
    load_env()
    from db import admin
    db = admin()
    drive = LocalFiles(local) if local else Drive()
    files = drive.inbox()
    if limit:
        files = files[:limit]
    print(f"{PIPELINE_VERSION}: {len(files)} file(s) in Inbox")
    runs = Runs(db)
    results = []
    if files:
        tax_ids = taxonomy_index(db)
        for f in files:
            if f["mimeType"] == "application/vnd.google-apps.folder":
                continue
            r = process(f, drive, db, runs, tax_ids)
            print(f"  -> {json.dumps(r, ensure_ascii=False)}")
            results.append(r)
    d = spot_disagreements(db, runs)
    if d:
        results.append(d)
    a = auto_review(db, runs)
    if a:
        results.append(a)
    return results


def auto_review(db, runs):
    """Decide routine review-queue items and pre-check new forecasts (auto_review.run). Runs after
    the disagreement check so new weak disagreements are closed in the same run. Never fails the run."""
    import auto_review as AR
    a = AR.run(db, runs)
    if not a:
        return None
    busy = any((a.get("rules") or {}).values()) or (a.get("check") or {}).get("checked") or a.get("error")
    if busy:
        print(f"  -> {json.dumps(a)}")
    return a if busy else None


def spot_disagreements(db, runs):
    """Compare claims not yet checked against other experts' claims (triangulate.sweep). Runs after
    every Inbox run, including empty ones, so a backlog or an earlier failure is picked up within
    15 minutes. Never fails the pipeline run."""
    if os.environ.get("TRIANGULATE", "1") == "0":
        return None
    try:
        from triangulate import sweep
        d = sweep(db, runs)
    except Exception as e:
        runs.close_open(f"disagreement check interrupted: {type(e).__name__}: {str(e)[:300]}")
        d = {"step": "disagreements", "error": f"{type(e).__name__}: {str(e)[:300]}"}
    if d.get("checked") or d.get("failed") or d.get("error"):
        print(f"  -> {json.dumps(d)}")
    return d if (d.get("checked") or d.get("failed") or d.get("error")) else None


def main():
    load_env()
    if "--list" in sys.argv:
        for f in Drive().inbox():
            print(f"{f['name']}  [{f['mimeType']}]  uploaded {f['createdTime'][:10]}")
        return
    limit = next((int(a.split("=")[1]) for a in sys.argv if a.startswith("--limit=")), None)
    local = [a for a in sys.argv[1:] if not a.startswith("--")] if "--local" in sys.argv else None
    results = run_once(limit, local)
    print(f"Total Claude cost: ${sum(r.get('cost_usd', 0) for r in results):.4f}")


if __name__ == "__main__":
    main()
