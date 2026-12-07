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


# Look and feel. Colours come from the --theme flags in the launchers (THEME_FLAGS); the CSS below adds
# what the theme can't: white cards on a light grey page, a pill-style top menu, quieter typography.
# Plain CSS using the system font, with no images, web fonts or JavaScript, so it costs no extra requests.
GREEN, GREEN_SOFT, INK, MUTED, LINE = "#3B6B55", "#E4EDE6", "#1B1F1D", "#5F6B65", "#E1E5E0"
THEME_FLAGS = ["--theme.base", "light", "--theme.primaryColor", GREEN, "--theme.backgroundColor", "#F6F7F4",
               "--theme.secondaryBackgroundColor", "#EDF0EC", "--theme.textColor", INK,
               "--theme.baseRadius", "0.5rem", "--theme.borderColor", LINE, "--theme.font", "sans-serif"]

CSS = f"""
<style>
.block-container {{padding-top: 2rem; padding-bottom: 3rem;}}
h1 {{font-weight: 700; letter-spacing: -0.025em; font-size: 2.1rem;}}
h2, h3, h4 {{font-weight: 650; letter-spacing: -0.015em;}}
[data-testid="stCaptionContainer"], .stCaption {{color: {MUTED};}}

/* top bar and menu */
[data-testid="stHeader"] {{background: #fff; border-bottom: 1px solid {LINE};}}
[data-testid="stHeader"] a, [data-testid="stHeader"] button {{font-weight: 550;}}
[data-testid="stHeader"] [aria-current="page"], [data-testid="stHeader"] a[aria-current="page"] {{
  background: {GREEN_SOFT}; color: {GREEN}; border-radius: 8px;}}
[data-testid="stSidebar"] {{background: #fff; border-right: 1px solid {LINE};}}

/* cards */
[data-testid="stMetric"] {{background: #fff; border: 1px solid {LINE}; border-radius: 10px; padding: 0.9rem 1.1rem;}}
[data-testid="stMetricLabel"] {{color: {MUTED}; font-size: 0.85rem;}}
[data-testid="stMetricValue"] {{font-weight: 700; color: {INK}; letter-spacing: -0.02em;}}
[data-testid="stExpander"] {{border: 1px solid {LINE}; border-radius: 10px; background: #fff;}}
[data-testid="stExpander"] summary {{font-weight: 550;}}
[data-testid="stVerticalBlockBorderWrapper"] {{border-radius: 10px;}}
[data-testid="stForm"] {{border: 1px solid {LINE}; border-radius: 10px; background: #fff;}}
[data-testid="stDataFrame"], [data-testid="stDataEditor"] {{border: 1px solid {LINE}; border-radius: 10px;}}
[data-testid="stAlert"] {{border-radius: 10px; border: none;}}

/* controls */
.stButton > button, .stFormSubmitButton > button, .stLinkButton > a, .stDownloadButton > button {{
  border-radius: 8px; font-weight: 550; border: 1px solid {LINE};}}
.stButton > button[kind="primary"], .stFormSubmitButton > button[kind="primary"] {{border-color: {GREEN};}}
.stTabs [data-baseweb="tab-list"] {{gap: 0.25rem; border-bottom: 1px solid {LINE};}}
.stTabs [data-baseweb="tab"] {{padding: 0.55rem 0.9rem;}}
blockquote {{border-left: 3px solid {GREEN}; background: #fff; padding: 0.5rem 1rem; border-radius: 0 8px 8px 0;}}
/* running indicator: replace Streamlit's animated sports figures with a plain spinner and label */
[data-testid="stStatusWidget"] {{font-size: 0.85rem; color: {MUTED}; display: flex; align-items: center; gap: 0.5rem;}}
[data-testid="stStatusWidget"] > * {{display: none !important;}}
[data-testid="stStatusWidget"]::before {{content: ""; width: 14px; height: 14px; border-radius: 50%;
  border: 2px solid {LINE}; border-top-color: {GREEN}; animation: ei-spin 0.8s linear infinite;}}
[data-testid="stStatusWidget"]::after {{content: "Running"; font-weight: 550;}}
@keyframes ei-spin {{to {{transform: rotate(360deg);}}}}
</style>
"""


def style():
    st.markdown(CSS, unsafe_allow_html=True)


def allowed(email):
    email = (email or "").strip().lower()
    rules = [r.strip().lower() for r in os.environ.get("ALLOWED_EMAILS", "").split(",") if r.strip()]
    return bool(email) and any(email == r or (r.startswith("@") and email.endswith(r)) for r in rules)


def _google_ok(sidebar=True):
    if not st.user.is_logged_in:
        st.title(":material/search: Expert Insights")
        st.write("Sign in with your Google account to continue.")
        st.button("Sign in with Google", type="primary", icon=":material/login:", on_click=st.login)
        return False
    if not allowed(st.user.email):
        st.error(f"{st.user.email} doesn't have access. Ask the admin to add you.", icon=":material/lock:")
        st.button("Sign out", on_click=st.logout)
        return False
    if sidebar:
        with st.sidebar:
            st.caption(f"Signed in as {st.user.email}")
            st.button("Sign out", icon=":material/logout:", on_click=st.logout)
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


def check_auth():
    """Sign-in only, no sidebar: called once by the entry point before the navigation is drawn, so
    nobody who isn't allowed in even sees the menu. Pages still call gate()."""
    style()
    ok = _google_ok(sidebar=False) if google_configured() else _password_ok()
    if not ok:
        st.stop()


def badge(text, colour="gray", icon=None):
    """Markdown for a small coloured label (colours: green, orange, red, blue, gray)."""
    return f":{colour}-badge[{(':material/' + icon + ': ') if icon else ''}{text}]"


def gate(*keys):
    style()
    ok = _google_ok() if google_configured() else _password_ok()
    if not ok:
        st.stop()
    missing = [k for k in keys if not os.environ.get(k)]
    if missing:
        st.error(f"Missing keys: {', '.join(missing)}. Add them to .env and restart.")
        st.stop()


def demo_mode():
    """Sidebar switch: show only the synthetic test calls, so a demo never shows real interview
    data. Remembered for the session across pages; ?demo=1 in the URL turns it on, so a
    bookmarked demo link opens in demo mode. DEMO_ONLY=1 in the environment forces it on."""
    if os.environ.get("DEMO_ONLY") == "1":
        st.sidebar.success("Demo deployment: synthetic test calls only")
        return True
    if "demo" not in st.session_state:
        st.session_state.demo = st.query_params.get("demo") == "1"

    def _flip():
        st.session_state.demo = st.session_state._demo_toggle
        if st.session_state.demo:
            st.query_params["demo"] = "1"
        else:
            st.query_params.pop("demo", None)

    st.sidebar.toggle("Demo mode: synthetic calls only", value=st.session_state.demo, key="_demo_toggle",
                      on_change=_flip, help="Searches, queues and dashboards show only the fictional test calls.")
    if st.session_state.demo:
        st.sidebar.info("Demo mode is on: everything shown comes from fictional test calls.")
    return st.session_state.demo
