"""
Drive pipeline on Modal (Tier 1 step 4).

  process_inbox   runs every 15 minutes: reads the Drive Inbox folder and processes each
                  transcript (scripts/pipeline.py). One container at a time, so two runs can
                  never pick up the same file.
  run_now         POST endpoint (Bearer token) that starts process_inbox immediately and
                  returns at once; the result shows in the Modal logs and in agent_runs.

Secrets (Modal):
  google-drive-sa   GOOGLE_SERVICE_ACCOUNT_JSON
  expert-intel-tier1      SUPABASE_SECRET_KEY, VOYAGE_API_KEY, ANTHROPIC_API_KEY, ANTHROPIC_WORKSPACE_ID
  api-auth-token    API_AUTH_TOKEN (for run_now)

Deploy:   modal deploy modal_pipeline.py
Test:     modal run modal_pipeline.py::process_inbox
"""

import modal
from fastapi import Header, HTTPException

app = modal.App("expert-intel-drive-pipeline")

image = (
    modal.Image.debian_slim(python_version="3.11")
    # anthropic pinned to the version the pipeline was tested with locally: on 2.x the profile
    # tool's nested `taxonomy` object came back as unparseable text (2026-12-01)
    .pip_install("anthropic==0.120.2", "supabase", "requests", "jsonschema", "python-docx",
                 "google-auth", "google-api-python-client", "fastapi[standard]")
    .add_local_file("commodity_taxonomy.json", "/root/commodity_taxonomy.json")
    .add_local_file("extraction_prompt.md", "/root/extraction_prompt.md")
    .add_local_file("extraction_schema.json", "/root/extraction_schema.json")
    .add_local_dir("scripts", "/root/scripts", ignore=["__pycache__", "*.pyc"])
)

SECRETS = [modal.Secret.from_name("google-drive-sa"), modal.Secret.from_name("expert-intel-tier1")]


@app.function(image=image, secrets=SECRETS, timeout=1800, max_containers=1,
              schedule=modal.Cron("*/15 * * * *"))
def process_inbox():
    import sys
    sys.path.insert(0, "/root/scripts")
    import pipeline
    return pipeline.run_once()


@app.function(image=image, secrets=[modal.Secret.from_name("api-auth-token")])
@modal.fastapi_endpoint(method="POST")
def run_now(authorization: str = Header(None)) -> dict:
    """Start an Inbox run now instead of waiting for the next 15-minute tick."""
    import hmac
    import os

    expected = os.environ.get("API_AUTH_TOKEN", "")
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing or invalid authorization header")
    if not expected or not hmac.compare_digest(authorization[len("Bearer "):], expected):
        raise HTTPException(status_code=403, detail="Invalid authentication token")

    call = process_inbox.spawn()
    return {"started": True, "call_id": call.object_id,
            "note": "Processing runs in the background; check the Processed/Quarantine folders or agent_runs."}
