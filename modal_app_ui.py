"""
Expert Insights on Modal (Tier 1 step 7).

  ui            the Streamlit app (search, review queue, ops dashboard) behind Google sign-in,
                at https://<modal-workspace>--expert-insights.modal.run. Refuses to start if
                sign-in isn't configured, so it can't be exposed without auth by mistake.
                Scales to zero when idle (scaledown_window=300), so it costs nothing between
                uses; the first visit after a quiet spell takes a cold start (~20-40 s).
  weekly_eval   the free retrieval eval every Monday 06:00 UTC; results go to eval_runs and
                show on the ops dashboard.

Secrets (Modal):
  expert-intel-tier1      SUPABASE_SECRET_KEY, VOYAGE_API_KEY, ANTHROPIC_API_KEY, ANTHROPIC_WORKSPACE_ID
  expert-intel-app-auth   GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, COOKIE_SECRET, ALLOWED_EMAILS

Deploy: modal deploy modal_app_ui.py
"""

from pathlib import Path

import modal

HERE = Path(__file__).parent       # paths below don't depend on where `modal deploy` is run from

APP_LABEL = "expert-insights"
# Must match the redirect URI registered in the Google OAuth client (<URL>/oauth2callback);
# if the Modal workspace or APP_LABEL changes, update the Google console too or sign-in fails.
import os
URL = f"https://{os.environ.get('MODAL_WORKSPACE', 'your-workspace')}--{APP_LABEL}.modal.run"

app = modal.App("expert-intel-app")

image = (
    modal.Image.debian_slim(python_version="3.11")
    # Versions as tested locally (anthropic 2.x changed tool-output handling, see modal_pipeline.py).
    # Authlib pinned to 1.6.5: from 1.6.6 set_state_data writes to the session even in cache mode,
    # and Streamlit passes session=None -> sign-in fails with "'NoneType' object does not support
    # item assignment" (2026-12-01).
    .pip_install("streamlit==1.50.0", "Authlib==1.6.5", "anthropic==0.120.2", "supabase==2.31.0",
                 "requests==2.32.5", "pandas==2.3.3", "jsonschema==4.25.1", "python-docx==1.2.0",
                 "google-auth==2.50.0", "google-api-python-client==2.198.0", "pypdf==5.1.0", "openpyxl==3.1.5")
    .add_local_file(str(HERE / "commodity_taxonomy.json"), "/root/commodity_taxonomy.json")
    .add_local_file(str(HERE / "extraction_prompt.md"), "/root/extraction_prompt.md")
    .add_local_file(str(HERE / "extraction_schema.json"), "/root/extraction_schema.json")
    .add_local_dir(str(HERE / "scripts"), "/root/scripts", ignore=["__pycache__", "*.pyc"])
)


@app.function(image=image,
              secrets=[modal.Secret.from_name("expert-intel-tier1"), modal.Secret.from_name("expert-intel-app-auth")],
              max_containers=1, min_containers=0, scaledown_window=300, timeout=3600,
              region="eu-west")     # next to the Supabase database: 80 ms per query instead of 350 ms from the US
@modal.concurrent(max_inputs=50)
@modal.web_server(8000, startup_timeout=120, label=APP_LABEL)
def ui():
    import os
    import subprocess
    import sys

    sys.path.insert(0, "/root/scripts")
    from streamlit_auth import write_secrets

    if not write_secrets(URL + "/oauth2callback", base="/root"):
        raise RuntimeError("Google sign-in is not configured (expert-intel-app-auth secret); refusing to serve")
    if not os.environ.get("ALLOWED_EMAILS", "").strip():
        raise RuntimeError("ALLOWED_EMAILS is empty; nobody could sign in")
    os.environ.pop("DEMO_PASSWORD", None)

    from ui_common import THEME_FLAGS

    subprocess.Popen(
        ["streamlit", "run", "/root/scripts/Expert_Insights.py",
         "--server.port", "8000", "--server.address", "0.0.0.0", "--server.headless", "true",
         "--browser.gatherUsageStats", "false", "--client.toolbarMode", "viewer",   # no "Deploy" button
         *THEME_FLAGS],
        cwd="/root")


@app.function(image=image, secrets=[modal.Secret.from_name("expert-intel-tier1")], timeout=1800,
              schedule=modal.Cron("0 6 * * 1"))
def weekly_eval():
    import sys
    sys.path.insert(0, "/root/scripts")
    import eval_search_tier1 as ev     # retrieval only (search + embeddings): makes no Claude calls
    try:
        summary = ev.main()
    except Exception as e:             # leave a failed row so the gap shows on the ops dashboard
        ev.save({"suite": "retrieval@tier1", "passed": 0, "total": 0, "ok": False,
                 "metrics": {"error": f"{type(e).__name__}: {e}"[:500]}})
        raise
    ev.save(summary)
    return {k: summary[k] for k in ("passed", "total", "ok")}
