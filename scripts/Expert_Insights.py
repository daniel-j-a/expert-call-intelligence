#!/usr/bin/env python3
"""
Expert Insights: entry point. Sets up sign-in and the top navigation, then runs the page picked.

Run:  double-click run_demo.command   (or: streamlit run scripts/Expert_Insights.py)
Pages: search_page.py (the Q&A search) and pages/*.py. Each page also calls gate() for the keys it needs.
"""

from pathlib import Path

from ui_common import check_auth

import streamlit as st                     # noqa: E402

ASSETS = Path(__file__).parent / "assets"
st.set_page_config(page_title="Expert Insights", page_icon=str(ASSETS / "icon.svg"), layout="wide")
check_auth()                               # not signed in: the sign-in screen, and no navigation is shown
st.logo(str(ASSETS / "logo.svg"), icon_image=str(ASSETS / "icon.svg"), size="large")

nav = st.navigation([
    st.Page("search_page.py", title="Search", icon=":material/search:", default=True),
    st.Page("pages/5_Experts.py", title="Experts", icon=":material/groups:", url_path="experts"),
    st.Page("pages/1_Review_queue.py", title="Review queue", icon=":material/inbox:", url_path="review"),
    st.Page("pages/4_Disagreements.py", title="Disagreements", icon=":material/compare_arrows:", url_path="disagreements"),
    st.Page("pages/3_Forecast_outcomes.py", title="Forecasts", icon=":material/target:", url_path="forecasts"),
    st.Page("pages/2_Ops_dashboard.py", title="Operations", icon=":material/monitoring:", url_path="operations"),
], position="top")
nav.run()
