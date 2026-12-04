#!/usr/bin/env python3
"""
Writes .streamlit/secrets.toml for Streamlit's built-in Google sign-in (st.login), from
environment variables, so the OAuth secrets live only in .env (local) or a Modal secret (hosted):

  GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET   OAuth client (Google Cloud > APIs & Services > Credentials)
  COOKIE_SECRET                            random string that signs the login cookie

Usage: python3 scripts/streamlit_auth.py local     # redirect to http://localhost:8501
       (Modal calls write_secrets() with the hosted URL)
Prints only whether sign-in is configured, never the values.
"""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCAL_REDIRECT = "http://localhost:8501/oauth2callback"


def configured():
    return all(os.environ.get(k) for k in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "COOKIE_SECRET"))


def write_secrets(redirect_uri, base=ROOT):
    """Write (or remove) <base>/.streamlit/secrets.toml. Returns True if sign-in is on."""
    path = Path(base) / ".streamlit" / "secrets.toml"
    if not configured():
        if path.exists():
            path.unlink()
        return False
    path.parent.mkdir(parents=True, exist_ok=True)

    def q(v):
        return '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'

    path.write_text(
        "[auth]\n"
        f"redirect_uri = {q(redirect_uri)}\n"
        f"cookie_secret = {q(os.environ['COOKIE_SECRET'])}\n"
        f"client_id = {q(os.environ['GOOGLE_CLIENT_ID'])}\n"
        f"client_secret = {q(os.environ['GOOGLE_CLIENT_SECRET'])}\n"
        'server_metadata_url = "https://accounts.google.com/.well-known/openid-configuration"\n')
    os.chmod(path, 0o600)
    return True


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT / "scripts"))
    from llm import load_env
    load_env()
    on = write_secrets(LOCAL_REDIRECT)
    print("Google sign-in: on" if on else "Google sign-in: off (password gate if DEMO_PASSWORD is set)")
