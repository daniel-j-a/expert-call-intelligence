"""
Shared bits for the Streamlit pages: keys from .env, sign-in, and who the current user is.

Sign-in, in order of preference:
  Google sign-in   when GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET / COOKIE_SECRET are set (the
                   launcher writes .streamlit/secrets.toml from them). Only addresses matching
                   ALLOWED_EMAILS get in: comma-separated, full addresses or whole domains
                   ("@example.com"). Empty ALLOWED_EMAILS lets nobody in (fail closed).
  Password         DEMO_PASSWORD, for running locally without Google sign-in.
  Open             neither set (local development only).
"""

import os

from llm import load_env

load_env()

import streamlit as st          # noqa: E402

from streamlit_auth import configured as google_configured   # noqa: E402


def allowed(email):
    email = (email or "").strip().lower()
    rules = [r.strip().lower() for r in os.environ.get("ALLOWED_EMAILS", "").split(",") if r.strip()]
    return bool(email) and any(email == r or (r.startswith("@") and email.endswith(r)) for r in rules)


def _google_ok():
    if not st.user.is_logged_in:
        st.title("Expert Insights")
        st.write("Sign in with your Google account to continue.")
        st.button("Sign in with Google", type="primary", on_click=st.login)
        return False
    if not allowed(st.user.email):
        st.error(f"{st.user.email} doesn't have access. Ask the admin to add you.")
        st.button("Sign out", on_click=st.logout)
        return False
    with st.sidebar:
        st.caption(f"Signed in as {st.user.email}")
        st.button("Sign out", on_click=st.logout)
    return True


def _password_ok():
    expected = os.environ.get("DEMO_PASSWORD")
    if not expected or st.session_state.get("authed"):
        return True
    pw = st.text_input("Password", type="password")
    if pw and pw == expected:
        st.session_state.authed = True
        st.rerun()
    elif pw:
        st.error("Wrong password")
    return False


def current_user():
    """Signed-in email, or None when running without Google sign-in"""
    try:
        return st.user.email if google_configured() and st.user.is_logged_in else None
    except Exception:
        return None


def gate(*keys):
    ok = _google_ok() if google_configured() else _password_ok()
    if not ok:
        st.stop()
    missing = [k for k in keys if not os.environ.get(k)]
    if missing:
        st.error(f"Missing keys: {', '.join(missing)}. Add them to .env and restart.")
        st.stop()
